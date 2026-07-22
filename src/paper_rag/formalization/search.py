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


def extract_signature(lean_code: str) -> str:
    """Extract declaration header up to `:=`."""
    idx = lean_code.find(":=")
    if idx != -1:
        return " ".join(lean_code[:idx].split())
    return " ".join(lean_code.split())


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


@dataclass(frozen=True)
class ProofSearchResult:
    success: bool
    final_code: str
    steps: list[ProofSearchStep] = field(default_factory=list)
    total_duration_ms: int = 0
    error_message: str | None = None
    verification_evidence: VerificationEvidence | None = None


def extract_lean_code(text: str) -> str:
    """Extract Lean 4 code block or clean string from LLM output."""
    match = re.search(r"```(?:lean4?|lean)?\s*\n(.*?)\n```", text, re.DOTALL | re.IGNORECASE)
    if match:
        return match.group(1).strip()
    return text.strip()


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

        initial_sig = extract_signature(initial_code)

        # Initial compile check
        req = CompileRequest(
            session_id=session_id,
            lean_source=current_code,
            toolchain_id=self.toolchain_id,
            timeout_s=self.timeout_s,
            memory_cap_gb=self.memory_cap_gb,
        )
        res = self.compiler.compile(req)
        step_0 = ProofSearchStep(
            step_index=0,
            tactic_code="initial",
            full_code=current_code,
            exit_code=res.exit_code,
            unsolved_goals=res.unsolved_goals,
            transitive_axioms=res.transitive_axioms,
            stdout=res.stdout,
            stderr=res.stderr,
            duration_ms=res.duration_ms,
        )
        steps.append(step_0)

        ev_0 = VerificationEvidence(
            compiler_exit_code=res.exit_code,
            target_declaration_exists=res.target_declaration_exists,
            unsolved_goals=res.unsolved_goals,
            transitive_axioms=res.transitive_axioms,
            axiom_allowlist=self.axiom_allowlist,
            compiled_source_hash=res.compiled_source_hash,
            submitted_source_hash=stable_hash(current_code),
        )
        try:
            if extract_signature(current_code) == initial_sig:
                assert_verification_evidence(ev_0)
                total_duration = int((time.perf_counter() - start_time) * 1000)
                return ProofSearchResult(
                    success=True,
                    final_code=current_code,
                    steps=steps,
                    total_duration_ms=total_duration,
                    verification_evidence=ev_0,
                )
        except PaperRagError:
            pass

        # Iterative search loop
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
                    "complete proof that closes all goals without using `sorry`."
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
                    from paper_rag.formalization.engine import _prepare_generation

                    _, generated_text = _prepare_generation(
                        session_id,
                        deps=self.form_deps,
                        system=gen_req.system,
                        user=prompt,
                        prompt_version="proof_search_v1",
                        extra_metadata={"proof_search_depth": depth},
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
                )

            # Update code safely: preserve exact statement signature
            cand_decl = first_declaration_name(tactic_code)
            if cand_decl is not None:
                if extract_signature(tactic_code) == initial_sig:
                    candidate_code = tactic_code
                else:
                    candidate_code = current_code
            else:
                candidate_code = re.sub(
                    r"\bby\s+sorry\b", f"by {tactic_code}", current_code, count=1
                )
                if candidate_code == current_code:
                    candidate_code = current_code.replace("sorry", tactic_code, 1)

            req = CompileRequest(
                session_id=session_id,
                lean_source=candidate_code,
                toolchain_id=self.toolchain_id,
                timeout_s=self.timeout_s,
                memory_cap_gb=self.memory_cap_gb,
            )
            res = self.compiler.compile(req)
            step = ProofSearchStep(
                step_index=depth,
                tactic_code=tactic_code,
                full_code=candidate_code,
                exit_code=res.exit_code,
                unsolved_goals=res.unsolved_goals,
                transitive_axioms=res.transitive_axioms,
                stdout=res.stdout,
                stderr=res.stderr,
                duration_ms=res.duration_ms,
            )
            steps.append(step)

            evidence = VerificationEvidence(
                compiler_exit_code=res.exit_code,
                target_declaration_exists=res.target_declaration_exists,
                unsolved_goals=res.unsolved_goals,
                transitive_axioms=res.transitive_axioms,
                axiom_allowlist=self.axiom_allowlist,
                compiled_source_hash=res.compiled_source_hash,
                submitted_source_hash=stable_hash(candidate_code),
            )

            try:
                if extract_signature(candidate_code) == initial_sig:
                    assert_verification_evidence(evidence)
                    total_duration = int((time.perf_counter() - start_time) * 1000)
                    return ProofSearchResult(
                        success=True,
                        final_code=candidate_code,
                        steps=steps,
                        total_duration_ms=total_duration,
                        verification_evidence=evidence,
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
            "Please provide a complete Lean 4 proof or candidate tactic sequence "
            "to close the goal. Respond inside a ```lean ... ``` code block."
        )
        return "\n\n".join(parts)
