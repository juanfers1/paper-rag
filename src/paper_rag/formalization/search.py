"""Closed-loop proof search engine (ProofSearchEngine).

Drives iterative tactic generation and verification against the sandboxed Lean 4 compiler
(SubprocessLeanCompiler / LeanCompiler protocol).
"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

from paper_rag.config import stable_hash
from paper_rag.domain.verification import (
    VerificationEvidence,
    assert_verification_evidence,
)
from paper_rag.errors import FormalizationError, PaperRagError
from paper_rag.formalization.lean import CompileRequest, LeanCompiler
from paper_rag.formalization.statements import first_declaration_name
from paper_rag.providers import GenerationRequest, LLMProvider, Message

logger = logging.getLogger(__name__)

DEFAULT_AXIOM_ALLOWLIST = ["propext", "Classical.choice", "Quot.sound"]

_ASSIGN_BY_SORRY_RE = re.compile(r":=\s*(?:by\s+)?sorry\b")


def _skip_lean_trivia(source: str, i: int) -> int:
    """Advance index past whitespace, line comments, block comments, and string literals."""
    n = len(source)
    while i < n:
        ch = source[i]
        nxt = source[i + 1] if i + 1 < n else ""
        if ch in " \t\r\n":
            i += 1
            continue
        if ch == "-" and nxt == "-":
            nl = source.find("\n", i)
            i = n if nl == -1 else nl + 1
            continue
        if ch == "/" and nxt == "-":
            end = source.find("-/", i + 2)
            i = n if end == -1 else end + 2
            continue
        if ch == '"':
            i += 1
            while i < n:
                if source[i] == "\\":
                    i += 2
                    continue
                if source[i] == '"':
                    i += 1
                    break
                i += 1
            continue
        break
    return i


def split_frozen_prefix_at_sorry(source: str) -> tuple[str, str] | None:
    """Split source at the first non-comment ``:= [by] sorry`` body placeholder.

    Returns ``(exact_prefix_including_:=_and_optional_by, suffix_after_sorry)``.
    The prefix is frozen byte-for-byte; proof search only splices a new body after it.
    """
    i = 0
    n = len(source)
    while i < n:
        i = _skip_lean_trivia(source, i)
        if i >= n:
            break
        match = _ASSIGN_BY_SORRY_RE.match(source, i)
        if match is not None:
            # Prefix ends after `:=` / `:= by` (group is full match including sorry).
            full = match.group(0)
            sorry_at = full.rfind("sorry")
            prefix_end = match.start() + sorry_at
            return source[:prefix_end], source[match.end() :]
        i += 1
    return None


def extract_proof_body(model_text: str) -> str:
    """Extract a proof body/tactics from model output; never trust a model-supplied header.

    If the model returns a full ``theorem|lemma ... := body``, only the body after the first
    non-comment ``:=`` is used. Leading ``by`` is stripped so it can be spliced after a frozen
    ``:= by `` prefix.
    """
    text = model_text.strip()
    if not text:
        return text

    i = _skip_lean_trivia(text, 0)
    rest = text[i:]
    if re.match(r"(?:theorem|lemma)\b", rest):
        j = i
        n = len(text)
        depth_paren = depth_bracket = depth_brace = 0
        while j < n:
            j = _skip_lean_trivia(text, j)
            if j >= n:
                break
            ch = text[j]
            nxt = text[j + 1] if j + 1 < n else ""
            if ch == "(":
                depth_paren += 1
            elif ch == ")":
                depth_paren = max(0, depth_paren - 1)
            elif ch == "[":
                depth_bracket += 1
            elif ch == "]":
                depth_bracket = max(0, depth_bracket - 1)
            elif ch == "{":
                depth_brace += 1
            elif ch == "}":
                depth_brace = max(0, depth_brace - 1)
            elif (
                ch == ":"
                and nxt == "="
                and depth_paren == 0
                and depth_bracket == 0
                and depth_brace == 0
            ):
                body = text[j + 2 :].strip()
                if body.startswith("by"):
                    # `by` alone or `by tactics`
                    body = body[2:].lstrip()
                return body
            j += 1
        return text

    # Bare tactics / term proof.
    if rest.startswith("by"):
        return rest[2:].lstrip()
    return text


def build_candidate_code(*, frozen_prefix: str, frozen_suffix: str, model_text: str) -> str:
    """Build candidate by splicing a model proof body under the exact frozen prefix.

    Never substitutes a model-supplied declaration header. The original proposition/signature
    is preserved byte-for-byte in ``frozen_prefix``.
    """
    body = extract_proof_body(model_text)
    if not body:
        return frozen_prefix + "sorry" + frozen_suffix
    return frozen_prefix + body + frozen_suffix


@dataclass(frozen=True)
class ProofSearchStep:
    step_index: int
    tactic_code: str
    full_code: str
    exit_code: int
    unsolved_goals: int
    transitive_axioms: list[str]
    stdout: str
    stderr: str
    duration_ms: int
    target_declaration_exists: bool
    compiled_source_hash: str | None
    timed_out: bool = False


@dataclass(frozen=True)
class ProofSearchResult:
    success: bool
    final_code: str
    steps: list[ProofSearchStep] = field(default_factory=list)
    total_duration_ms: int = 0
    error_message: str | None = None
    verification_evidence: VerificationEvidence | None = None
    cost_cap_exceeded: bool = False
    cost_cap_job_id: str | None = None
    cost_cap_message: str | None = None
    frozen_prefix: str | None = None


def extract_lean_code(text: str) -> str:
    """Extract Lean 4 code block or clean string from LLM output."""
    match = re.search(r"```(?:lean4?|lean)?\s*\n(.*?)\n```", text, re.DOTALL | re.IGNORECASE)
    if match:
        return match.group(1).strip()
    return text.strip()


def _step_from_compile(
    *,
    step_index: int,
    tactic_code: str,
    full_code: str,
    res: Any,
) -> ProofSearchStep:
    return ProofSearchStep(
        step_index=step_index,
        tactic_code=tactic_code,
        full_code=full_code,
        exit_code=res.exit_code,
        unsolved_goals=res.unsolved_goals,
        transitive_axioms=list(res.transitive_axioms),
        stdout=res.stdout,
        stderr=res.stderr,
        duration_ms=res.duration_ms,
        target_declaration_exists=bool(res.target_declaration_exists),
        compiled_source_hash=res.compiled_source_hash,
        timed_out=bool(res.timed_out),
    )


def _evidence_for(
    *,
    full_code: str,
    res: Any,
    axiom_allowlist: list[str],
) -> VerificationEvidence:
    return VerificationEvidence(
        compiler_exit_code=res.exit_code,
        target_declaration_exists=res.target_declaration_exists,
        unsolved_goals=res.unsolved_goals,
        transitive_axioms=list(res.transitive_axioms),
        axiom_allowlist=axiom_allowlist,
        compiled_source_hash=res.compiled_source_hash,
        submitted_source_hash=stable_hash(full_code),
    )


class ProofSearchEngine:
    """Closed-loop prover: asks LLM for proof tactics and verifies each step in Lean 4."""

    def __init__(
        self,
        compiler: LeanCompiler,
        provider: LLMProvider,
        model_id: str,
        toolchain_id: str,
        *,
        max_depth: int = 5,
        timeout_s: int = 30,
        memory_cap_gb: int = 4,
        form_deps: Any | None = None,
        axiom_allowlist: list[str] | None = None,
    ) -> None:
        self.compiler = compiler
        self.provider = provider
        self.model_id = model_id
        self.toolchain_id = toolchain_id
        self.max_depth = max_depth
        self.timeout_s = timeout_s
        self.memory_cap_gb = memory_cap_gb
        self.form_deps = form_deps
        self.axiom_allowlist = (
            axiom_allowlist if axiom_allowlist is not None else DEFAULT_AXIOM_ALLOWLIST
        )

    def search(
        self,
        session_id: str,
        initial_code: str,
        statement_text: str = "",
        premises: Sequence[str] = (),
    ) -> ProofSearchResult:
        """Run iterative proof search to attempt replacing `sorry` with a verified proof."""
        start_time = time.perf_counter()
        steps: list[ProofSearchStep] = []
        current_code = initial_code

        target_decl_name = first_declaration_name(initial_code)
        if not target_decl_name:
            raise FormalizationError(
                "Initial code does not contain a valid theorem or lemma declaration"
            )

        split = split_frozen_prefix_at_sorry(initial_code)
        frozen_prefix: str | None
        frozen_suffix: str
        if split is not None:
            frozen_prefix, frozen_suffix = split
        else:
            frozen_prefix = None
            frozen_suffix = ""

        # Initial compile check
        req = CompileRequest(
            session_id=session_id,
            lean_source=current_code,
            toolchain_id=self.toolchain_id,
            timeout_s=self.timeout_s,
            memory_cap_gb=self.memory_cap_gb,
        )
        res = self.compiler.compile(req)
        steps.append(
            _step_from_compile(step_index=0, tactic_code="initial", full_code=current_code, res=res)
        )

        ev_0 = _evidence_for(full_code=current_code, res=res, axiom_allowlist=self.axiom_allowlist)
        try:
            assert_verification_evidence(ev_0)
            # Already closed without search (no sorry body, or already proved).
            total_duration = int((time.perf_counter() - start_time) * 1000)
            return ProofSearchResult(
                success=True,
                final_code=current_code,
                steps=steps,
                total_duration_ms=total_duration,
                verification_evidence=ev_0,
                frozen_prefix=frozen_prefix,
            )
        except PaperRagError:
            pass

        if frozen_prefix is None:
            total_duration = int((time.perf_counter() - start_time) * 1000)
            return ProofSearchResult(
                success=False,
                final_code=current_code,
                steps=steps,
                total_duration_ms=total_duration,
                error_message=(
                    "initial code has no `:= [by] sorry` placeholder to replace; "
                    "cannot run proof search without mutating the declaration header"
                ),
                frozen_prefix=None,
            )

        # Iterative search loop — only splice bodies under the frozen prefix.
        for depth in range(1, self.max_depth + 1):
            prompt = self._build_proposer_prompt(
                statement_text=statement_text,
                current_code=current_code,
                compiler_output=f"{res.stdout}\n{res.stderr}".strip(),
                unsolved_goals=res.unsolved_goals,
                premises=premises,
            )

            gen_req = GenerationRequest(
                task="formalization",
                system=(
                    "You are an expert Lean 4 formal prover. "
                    "Your goal is to replace `by sorry` with valid Lean 4 tactics or a "
                    "complete proof that closes all goals without using `sorry`. "
                    "Prefer a tactic sequence or proof term only; if you return a full "
                    "declaration, only the proof body after `:=` will be used — the "
                    "original statement signature is frozen and cannot be changed."
                ),
                messages=[Message(role="user", content=prompt)],
                params={"temperature": 0.2},
                max_tokens=1024,
                metadata={
                    "formalization_session_id": session_id,
                    "formalization_step": "proof_search",
                },
            )

            try:
                if self.form_deps is not None:
                    from paper_rag.formalization.engine import (
                        _CostCapExceeded,
                        _prepare_generation,
                    )

                    try:
                        _, generated_text = _prepare_generation(
                            session_id,
                            deps=self.form_deps,
                            system=gen_req.system,
                            user=prompt,
                            prompt_version="proof_search_v1",
                            extra_metadata={
                                "formalization_step": "proof_search",
                                "proof_search_depth": depth,
                            },
                        )
                    except _CostCapExceeded as exc:
                        total_duration = int((time.perf_counter() - start_time) * 1000)
                        return ProofSearchResult(
                            success=False,
                            final_code=current_code,
                            steps=steps,
                            total_duration_ms=total_duration,
                            error_message=exc.message,
                            cost_cap_exceeded=True,
                            cost_cap_job_id=exc.job_id,
                            cost_cap_message=exc.message,
                            frozen_prefix=frozen_prefix,
                        )
                    tactic_code = extract_lean_code(generated_text)
                else:
                    gen_res = self.provider.generate(self.model_id, gen_req)
                    tactic_code = extract_lean_code(gen_res.text)
            except Exception as exc:
                logger.warning("Proof search LLM generation failed at depth %d: %s", depth, exc)
                total_duration = int((time.perf_counter() - start_time) * 1000)
                return ProofSearchResult(
                    success=False,
                    final_code=current_code,
                    steps=steps,
                    total_duration_ms=total_duration,
                    error_message=f"LLM generation failed: {exc}",
                    frozen_prefix=frozen_prefix,
                )

            candidate_code = build_candidate_code(
                frozen_prefix=frozen_prefix,
                frozen_suffix=frozen_suffix,
                model_text=tactic_code,
            )
            # Hard invariant: header bytes never change.
            if not candidate_code.startswith(frozen_prefix):
                candidate_code = current_code

            if candidate_code == current_code and depth > 1:
                steps.append(
                    ProofSearchStep(
                        step_index=depth,
                        tactic_code=tactic_code,
                        full_code=candidate_code,
                        exit_code=res.exit_code,
                        unsolved_goals=res.unsolved_goals,
                        transitive_axioms=list(res.transitive_axioms),
                        stdout=res.stdout,
                        stderr=res.stderr,
                        duration_ms=0,
                        target_declaration_exists=bool(res.target_declaration_exists),
                        compiled_source_hash=res.compiled_source_hash,
                        timed_out=bool(res.timed_out),
                    )
                )
                continue

            req = CompileRequest(
                session_id=session_id,
                lean_source=candidate_code,
                toolchain_id=self.toolchain_id,
                timeout_s=self.timeout_s,
                memory_cap_gb=self.memory_cap_gb,
            )
            res = self.compiler.compile(req)
            step = _step_from_compile(
                step_index=depth,
                tactic_code=tactic_code,
                full_code=candidate_code,
                res=res,
            )
            steps.append(step)
            current_code = candidate_code

            evidence = _evidence_for(
                full_code=candidate_code, res=res, axiom_allowlist=self.axiom_allowlist
            )
            try:
                # Evidence must describe this exact candidate source.
                if evidence.submitted_source_hash != stable_hash(candidate_code):
                    raise FormalizationError("evidence hash mismatch for candidate")
                if not candidate_code.startswith(frozen_prefix):
                    raise FormalizationError("candidate mutated frozen declaration prefix")
                assert_verification_evidence(evidence)
                total_duration = int((time.perf_counter() - start_time) * 1000)
                return ProofSearchResult(
                    success=True,
                    final_code=candidate_code,
                    steps=steps,
                    total_duration_ms=total_duration,
                    verification_evidence=evidence,
                    frozen_prefix=frozen_prefix,
                )
            except PaperRagError:
                pass

        total_duration = int((time.perf_counter() - start_time) * 1000)
        return ProofSearchResult(
            success=False,
            final_code=current_code,
            steps=steps,
            total_duration_ms=total_duration,
            error_message="Reached maximum search depth without closing proof",
            frozen_prefix=frozen_prefix,
        )

    def _build_proposer_prompt(
        self,
        statement_text: str,
        current_code: str,
        compiler_output: str,
        unsolved_goals: int,
        premises: Sequence[str],
    ) -> str:
        parts = []
        if statement_text:
            parts.append(f"Informal Statement: {statement_text}")
        parts.append(f"Current Lean 4 Code:\n```lean\n{current_code}\n```")
        if compiler_output:
            parts.append(f"Lean 4 Compiler Output:\n```\n{compiler_output}\n```")
        parts.append(f"Unsolved Goals Count: {unsolved_goals}")
        if premises:
            premise_list = "\n".join(f"- {p}" for p in premises)
            parts.append(f"Relevant Mathlib Premises / Tactics:\n{premise_list}")

        parts.append(
            "Please provide a complete Lean 4 proof body or candidate tactic sequence "
            "to close the goal (the declaration header is frozen). "
            "Respond inside a ```lean ... ``` code block."
        )
        return "\n\n".join(parts)
