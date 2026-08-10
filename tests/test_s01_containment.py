"""S01 containment tests — spies inside the wrapper, at the real trust boundaries.

Sol's PR #14 review rejected the previous version of this module as a set of false
positives: it called gate *helpers* directly and asserted that unrelated, unwired
mocks were untouched. Those tests would have stayed green with the gates deleted
from every real entry point.

The rules this rewrite follows, from Sol's design-review amendments:

- **Amendment 2 — spies go inside the wrapper.** A remote-boundary test installs
  its recording fake as the *inner transport* of a remote ``ContainedProvider``
  and asserts that inner spy stays at zero calls. An unwrapped injected fake
  proves nothing about containment; it is acceptable only in unrelated
  deterministic unit tests whose explicit purpose is to bypass production
  transport construction (``tests/test_gui_app.py`` etc.).
- **Amendment 3 — the ASGI test instruments the raw ``receive`` callable outside
  the whole app** and proves exactly zero calls and zero body bytes, plus zero
  route and parser activity. The real CLI parser spy is retained separately.
- **Amendment 4 — locality is adversarial**, covering malformed URLs, credential
  tricks, non-HTTP(S) schemes, IPv6, and keyless remote endpoints.
- **Amendment 6 — the posture is "all non-loopback sends blocked"**, not "sends
  known to carry excerpts". Tests assert refusal by endpoint locality, never by
  task name.

Collection visibility (private/default/project/public) is swept where the boundary
is collection-aware.
"""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from paper_rag.config import AppConfig
from paper_rag.domain.capabilities import CapabilityDisabled
from paper_rag.domain.locality import is_loopback_url, model_is_local, provider_is_local
from paper_rag.errors import PaperRagError
from paper_rag.providers import ContainedProvider, GenerationRequest, build_provider_clients

# Module-level marker: every containment test is a required-CI security regression.
pytestmark = pytest.mark.security_regression

FIXTURES = Path(__file__).parent / "fixtures"

# The four visibilities S01 must sweep. The literal ``default`` collection follows
# the same resolved-scope path as every named collection; the rest are configured
# in _config_yaml with no model restrictions, so
# policy admits every one of them and containment is provably what refuses.
COLLECTION_VISIBILITIES = ("default", "private-notes", "project-notes", "public-papers")


# --- helpers -----------------------------------------------------------------


DEFAULT_RETRIEVAL_BLOCK = "retrieval: {top_k: 5, embedder: test-hash}"


def _fusion_retrieval_block(*, min_fused_score: float = 0.0) -> str:
    """Fusion retrieval config with one wired signal.

    Abstention is driven by ``min_fused_score``, not ``min_signals``: config
    validation rejects ``min_signals`` greater than the number of configured
    signals, so that lever cannot express "gate abstains" at all. A single RRF
    signal at rank 1 with ``k=60`` scores ~0.0164, so any threshold comfortably
    above that abstains and ``0.0`` admits.
    """
    return f"""retrieval:
  top_k: 5
  embedder: test-hash
  mode: fusion
  fusion: {{k: 60, signals: [lexical]}}
  gate: {{min_fused_score: {min_fused_score}, min_signals: 1, enabled: true}}"""


def _config_yaml(
    tmp_path: Path,
    *,
    base_url: str,
    requires_api_key: bool = False,
    retrieval_block: str = DEFAULT_RETRIEVAL_BLOCK,
) -> str:
    """Config with a single provider whose locality is the variable under test.

    The three named collections cover the visibilities S01 must sweep and carry
    **no** ``allowed_models``/``allowed_retention_classes`` restrictions. That is
    deliberate: a restricted or unknown collection is rejected by
    ``PolicyEngine.decide`` *before* the transport is reached, which would leave
    the spy at zero calls for the wrong reason and reproduce exactly the
    false-positive class this suite exists to prevent.
    """
    key_flag = str(requires_api_key).lower()
    return f"""
providers:
  fake: {{type: openai-compatible, base_url: {base_url}, requires_api_key: {key_flag}}}
models:
  fake/model: {{provider: fake, retention_class: local-only}}
tasks:
  ask: {{models: [fake/model]}}
  proof_guidance: {{models: [fake/model]}}
  formalization: {{models: [fake/model], require_tool_execution: false}}
  evaluation: {{fallback_disabled: true}}
collections:
  public-papers: {{visibility: public}}
  private-notes: {{visibility: private}}
  project-notes: {{visibility: project}}
chunking: {{size: 220, overlap: 30}}
{retrieval_block}
paths:
  db: {tmp_path / "data.sqlite3"}
  chroma: {tmp_path / "chroma"}
  raw_pdfs: {tmp_path / "raw"}
  golden: {tmp_path / "golden"}
  reports: {tmp_path / "reports"}
"""


def make_config(
    tmp_path: Path,
    *,
    base_url: str,
    requires_api_key: bool = False,
    retrieval_block: str = DEFAULT_RETRIEVAL_BLOCK,
) -> AppConfig:
    path = tmp_path / "config.yaml"
    path.write_text(
        _config_yaml(
            tmp_path,
            base_url=base_url,
            requires_api_key=requires_api_key,
            retrieval_block=retrieval_block,
        ),
        encoding="utf-8",
    )
    return AppConfig.load(path, env={"FAKE_API_KEY": "x"})


class SpyTransport:
    """Recording transport. Reaching it at all is the containment failure."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, Any]] = []

    def generate(self, model_id: str, request: Any) -> Any:
        self.calls.append((model_id, request))
        raise AssertionError(
            "inner transport was reached — S01 containment failed at the .generate() boundary"
        )


def remote_contained(spy: SpyTransport) -> ContainedProvider:
    """A remote ContainedProvider whose *inner* transport is the recording spy."""
    return ContainedProvider(
        spy,
        provider_name="fake",
        is_local=False,
        remote_sends_allowed=False,
    )


def a_request(task: str = "ask") -> GenerationRequest:
    from paper_rag.providers import Message

    return GenerationRequest(
        task=task,
        system="s",
        messages=[Message(role="user", content="excerpt-bearing prompt")],
        max_tokens=16,
    )


# === Boundary A: locality classification (amendment 4) ========================


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1:8080/v1",
        "http://127.0.0.1/v1",
        "http://localhost:1234/v1",
        "http://LOCALHOST:1234/v1",
        "http://localhost./v1",
        "http://[::1]:8080/v1",
        "http://127.5.6.7/v1",  # all of 127/8 is loopback
        "https://127.0.0.1:8443/v1",
    ],
)
def test_loopback_urls_classify_as_local(url: str) -> None:
    assert is_loopback_url(url) is True


@pytest.mark.parametrize(
    "url",
    [
        None,
        "",
        "   ",
        123,
        "not a url",
        "example.com",  # no scheme
        "ftp://127.0.0.1/v1",  # non-HTTP(S) scheme
        "file:///etc/passwd",
        "http://127.0.0.1@evil.example/v1",  # credentials trick: real host is evil.example
        "http://user:pw@127.0.0.1/v1",  # credentials present at all
        "http://127.0.0.1:notaport/v1",  # malformed port
        "http://localhost.evil.example/v1",  # suffix confusion
        "http://notlocalhost/v1",
        "http://api.openai.com/v1",
        "https://api.anthropic.com",
        "http://0.0.0.0:8080/v1",  # wildcard bind is not loopback
        "http://169.254.169.254/latest",  # cloud metadata
        "http://[::ffff:127.0.0.1]/v1",  # IPv4-mapped: fail closed
        "http://192.168.1.10:1234/v1",  # LAN is not this machine
    ],
)
def test_non_loopback_and_malformed_urls_classify_as_remote(url: object) -> None:
    assert is_loopback_url(url) is False


def test_requires_api_key_false_does_not_make_a_remote_endpoint_local(tmp_path: Path) -> None:
    """Sol P1 #5: authentication requirements are not evidence of network locality."""
    config = make_config(tmp_path, base_url="https://api.example.com/v1", requires_api_key=False)
    assert provider_is_local(config.providers["fake"]) is False
    assert model_is_local(config, "fake/model") is False


def test_unknown_model_or_provider_is_treated_as_remote(tmp_path: Path) -> None:
    """Fail-closed: an id we cannot resolve must never be labelled local."""
    config = make_config(tmp_path, base_url="http://127.0.0.1:1/v1")
    assert model_is_local(config, "no/such-model") is False


# === Boundary B: the wrap happens once, at the production seam (amendment 1) ==


def test_build_provider_clients_wraps_every_client_once(tmp_path: Path) -> None:
    config = make_config(tmp_path, base_url="https://api.example.com/v1")
    clients = build_provider_clients(config, env={"FAKE_API_KEY": "x"})
    assert set(clients) == {"fake"}
    client = clients["fake"]
    assert isinstance(client, ContainedProvider), (
        "build_provider_clients must return contained transports; an unwrapped client "
        "here means every downstream caller is ungated"
    )
    assert not isinstance(client.inner, ContainedProvider), (
        "double wrapping detected — the gate must be applied exactly once at this seam"
    )
    assert client.is_local is False


def test_build_provider_clients_marks_loopback_provider_local(tmp_path: Path) -> None:
    config = make_config(tmp_path, base_url="http://127.0.0.1:11434/v1")
    client = build_provider_clients(config, env={})["fake"]
    assert isinstance(client, ContainedProvider)
    assert client.is_local is True


def test_gui_formalize_view_does_not_wrap_a_second_time() -> None:
    """Amendment 1: no selected-model wrapper in gui/views/formalize.py.

    That object is a ``ProviderRegistry``, not a raw SDK transport; wrapping it
    would double-gate and mislabel it.
    """
    repo_root = Path(__file__).resolve().parents[1]
    view = repo_root / "src" / "paper_rag" / "gui" / "views" / "formalize.py"
    source = view.read_text(encoding="utf-8")
    assert "ContainedProvider" not in source, (
        "gui/views/formalize.py must not construct a second ContainedProvider; "
        "containment is applied once in providers.registry.build_provider_clients"
    )


# === Boundary C: remote transport sends (amendments 2 and 6) ==================


def test_contained_provider_refuses_before_touching_inner_transport() -> None:
    spy = SpyTransport()
    provider = remote_contained(spy)
    with pytest.raises(CapabilityDisabled):
        provider.generate("fake/model", a_request())
    assert spy.calls == [], "inner transport was reached despite a remote endpoint"


@pytest.mark.parametrize("task", ["ask", "proof_guidance", "formalization", "segmentation"])
def test_refusal_is_by_endpoint_locality_not_task_label(task: str) -> None:
    """Amendment 6: no caller escapes by being labelled 'non-RAG'."""
    spy = SpyTransport()
    provider = remote_contained(spy)
    with pytest.raises(CapabilityDisabled):
        provider.generate("fake/model", a_request(task))
    assert spy.calls == []


def test_local_loopback_provider_still_reaches_its_inner_transport() -> None:
    """Local-only paths must remain usable (Sol P1 #2's compatibility half)."""
    calls: list[tuple[str, Any]] = []

    class LocalTransport:
        def generate(self, model_id: str, request: Any) -> Any:
            calls.append((model_id, request))
            return "ok"

    provider = ContainedProvider(
        LocalTransport(),
        provider_name="fake",
        is_local=True,
        remote_sends_allowed=False,
    )
    assert provider.generate("fake/model", a_request()) == "ok"
    assert len(calls) == 1, "a verified loopback endpoint must not be contained"


def _database(tmp_path: Path, config: AppConfig) -> tuple[Any, Any, str]:
    """Real migrated SQLite + bootstrap. Returns (database, connection, project_id)."""
    from paper_rag.db import Database, SourceDocumentsRepo, ensure_bootstrap

    database = Database(tmp_path / "data.sqlite3", check_same_thread=False)
    database.migrate()
    connection = database.connect()
    ids = ensure_bootstrap(connection, config)
    documents = SourceDocumentsRepo(connection)
    for row in connection.execute("SELECT id FROM collections").fetchall():
        documents.upsert(
            collection_id=str(row["id"]),
            external_id="paper-1",
            title="Universal Properties",
            content_hash="d" * 64,
            metadata={"authors": ["A. Author"]},
        )
    return database, connection, str(ids["project_id"])


def _scope(connection: Any, project_id: str, collection: str) -> Any:
    from paper_rag.collection_scope import resolve_collection_scope

    return resolve_collection_scope(connection, project_id=project_id, collection_name=collection)


def _seed_proof_unit(connection: Any, project_id: str, scope: Any, config: AppConfig) -> Any:
    from paper_rag.db import JobsRepo, ProofUnitsRepo, SourceDocumentsRepo

    source = SourceDocumentsRepo(connection).get_by_collection_and_external_id(
        scope.collection_id, "paper-1"
    )
    assert source is not None
    fixture_job, _ = JobsRepo(connection).get_or_create(
        project_id=project_id,
        task_name="segmentation",
        idempotency_key=f"segment:s01-containment:{scope.collection_id}",
        requested_model_id="fake/model",
        prompt_version="seg-v1",
        config_hash=config.config_hash,
        input_content_hash="d" * 64,
    )
    proof_units = ProofUnitsRepo(connection)
    proof_units.add_proposed(
        unit_id="proof-unit-1",
        source_document_id=str(source["id"]),
        paper_id="paper-1",
        statement_text="Every cone has a limit.",
        proof_text="Use the universal property.",
        char_start=0,
        char_end=56,
        statement_char_start=0,
        statement_char_end=23,
        proof_char_start=24,
        proof_char_end=56,
        statement_kind="theorem",
        parser_version="v0",
        job_id=fixture_job,
    )
    proof_units.set_review("proof-unit-1", status="validated", review_metadata={"reviewer": "test"})
    return proof_units


def _contained_registry(
    config: AppConfig,
    connection: Any,
    project_id: str,
    client: Any,
    *,
    prompt_version: str = "v1",
) -> Any:
    """A real ``ProviderRegistry`` whose only client is a ``ContainedProvider``.

    Production consumers receive *this* object, so anything they route through it
    must pass the wrapper to reach a transport. ``prompt_version`` matters for the
    Socratic path, which refuses a registry whose version disagrees with
    ``SocraticDeps.prompt_version`` before it ever reaches generation.
    """
    from paper_rag.db import JobsRepo, ProviderCallsRepo
    from paper_rag.providers import ProviderRegistry
    from paper_rag.providers.retry import RetryPolicy

    return ProviderRegistry(
        config,
        JobsRepo(connection),
        ProviderCallsRepo(connection),
        {"fake": client},
        project_id=project_id,
        prompt_version=prompt_version,
        retry=RetryPolicy(max_attempts=1),
    )


class _StaticStore:
    """Minimal ``VectorStore`` stand-in returning one hit.

    Retrieval is not the boundary under test; the point is that ``ask()`` reaches
    its send boundary with real excerpt content in the request. ``queries``
    records calls so a test can prove retrieval actually ran — otherwise a spy at
    zero could mean "ask() never got that far".
    """

    def __init__(self) -> None:
        self.queries: list[str] = []

    def query(self, question: str, top_k: int, *, scope: Any) -> list[Any]:
        from paper_rag.core.models import Hit

        self.queries.append(question)
        return [
            Hit(
                chunk_id="chunk-1",
                paper_id="paper-1",
                title="Universal Properties",
                authors=["A. Author"],
                chunk_index=0,
                score=0.9,
                text="A limit is a terminal object in the category of cones.",
            )
        ]

    def list_papers(self) -> list[Any]:
        """Used by the fusion context builder to title each candidate."""
        from paper_rag.core.models import PaperSummary

        return [
            PaperSummary(
                paper_id="paper-1",
                title="Universal Properties",
                authors=["A. Author"],
                chunks=1,
            )
        ]


class _StaticSignal:
    """Deterministic local retrieval signal (no provider involvement)."""

    def __init__(self, name: str = "lexical", *, proof_id: str | None = None) -> None:
        self.name = name
        self.proof_id = proof_id

    def retrieve(self, query: str, top_k: int, *, scope: Any) -> list[Any]:
        from paper_rag.config import PARSER_VERSION
        from paper_rag.retrieval import SignalHit

        return [
            SignalHit(
                signal=self.name,  # type: ignore[arg-type]
                rank=1,
                score=1.0,
                paper_id="paper-1",
                chunk_id="chunk-1",
                proof_id=self.proof_id,
                text=query,
                start_index=0,
                parser_version=PARSER_VERSION,
            )
        ]


class _LocalTransport:
    """Records calls and returns a valid result — the loopback positive control."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, Any]] = []

    def generate(self, model_id: str, request: Any) -> Any:
        from paper_rag.providers import GenerationResult

        self.calls.append((model_id, request))
        return GenerationResult(
            text="(local answer)",
            model_id=model_id,
            requested_model_id=model_id,
            provider="fake",
            input_tokens=1,
            output_tokens=1,
            stop_reason="stop",
            latency_ms=1,
            record_id=0,
        )


def _assert_containment_refused(excinfo: Any, context: str) -> None:
    """The refusal must be *containment*, not policy, config, or a broken fixture.

    Without this, a spy at zero calls proves nothing: an unknown collection, a
    restricted model, or a missing repo would also produce an exception with an
    untouched transport. That is precisely the false-positive class Sol rejected
    twice, so every path assertion routes through here.
    """
    message = str(excinfo.value)
    assert "containment-disabled" in message, (
        f"{context} failed for a reason other than S01 containment: {excinfo.value!r}. "
        "The zero-call assertion below would then be meaningless."
    )


# --- baseline ask(), swept across collection visibility ----------------------


@pytest.mark.parametrize("collection", COLLECTION_VISIBILITIES)
def test_baseline_ask_refuses_remote_transport_for_every_collection(
    tmp_path: Path, collection: str
) -> None:
    """Real ``core.ask.ask()`` per visibility, with the collection actually wired.

    The previous version of this test parameterized ``collection`` and never used
    the value, so all four cases executed an identical bare ``registry.generate()``
    — Sol's re-review finding. Here the value reaches ``AskDeps`` and therefore
    ``PolicyEngine.decide``, so collection-specific control flow is genuinely
    exercised.
    """
    from paper_rag.core.ask import AskDeps, ask
    from paper_rag.db import JobsRepo
    from paper_rag.policy import PolicyEngine

    config = make_config(tmp_path, base_url="https://api.example.com/v1")
    _db, connection, project_id = _database(tmp_path, config)
    spy = SpyTransport()
    store = _StaticStore()
    deps = AskDeps(
        store=store,
        engine=PolicyEngine(config),
        providers=_contained_registry(config, connection, project_id, remote_contained(spy)),
        scope=_scope(connection, project_id, collection),
        connection=connection,
        top_k=3,
        jobs=JobsRepo(connection),
    )

    with pytest.raises(PaperRagError) as excinfo:
        ask("what is a limit?", deps=deps)

    _assert_containment_refused(excinfo, f"baseline ask(collection={collection!r})")
    assert spy.calls == [], f"remote transport reached for collection={collection!r}"
    assert store.queries, "retrieval never ran; ask() did not reach its send boundary"


# --- fusion: both the admitting and the abstaining gate ----------------------


def test_fusion_ask_refuses_remote_transport_when_the_gate_admits(tmp_path: Path) -> None:
    """Non-abstaining fusion reaches the send boundary and is refused there."""
    from paper_rag.core.ask import AskDeps, ask
    from paper_rag.db import JobsRepo, ProofUnitsRepo
    from paper_rag.policy import PolicyEngine
    from paper_rag.retrieval import FusionDeps

    config = make_config(
        tmp_path,
        base_url="https://api.example.com/v1",
        retrieval_block=_fusion_retrieval_block(),
    )
    _db, connection, project_id = _database(tmp_path, config)
    spy = SpyTransport()
    deps = AskDeps(
        store=_StaticStore(),
        engine=PolicyEngine(config),
        providers=_contained_registry(config, connection, project_id, remote_contained(spy)),
        scope=_scope(connection, project_id, "public-papers"),
        connection=connection,
        mode="fusion",
        fusion=FusionDeps(
            config=config.retrieval,
            signals={"lexical": _StaticSignal()},
            proof_units=ProofUnitsRepo(connection),
        ),
        jobs=JobsRepo(connection),
    )

    with pytest.raises(PaperRagError) as excinfo:
        ask("what is a limit?", deps=deps)

    _assert_containment_refused(excinfo, "fusion ask (gate admitting)")
    assert spy.calls == []


def test_fusion_abstention_still_works_and_sends_nothing(tmp_path: Path) -> None:
    """Amendment 6: abstentions are unaffected because no transport send occurs.

    A ``min_fused_score`` far above the single signal's achievable RRF score makes
    the gate abstain. This must return a normal ``AbstentionAnswer`` — *not* a
    containment error — proving S01 did not break the no-send path.
    """
    from paper_rag.core.ask import AskDeps, ask
    from paper_rag.core.models import AbstentionAnswer
    from paper_rag.db import JobsRepo, ProofUnitsRepo
    from paper_rag.policy import PolicyEngine
    from paper_rag.retrieval import FusionDeps

    config = make_config(
        tmp_path,
        base_url="https://api.example.com/v1",
        retrieval_block=_fusion_retrieval_block(min_fused_score=0.9),
    )
    _db, connection, project_id = _database(tmp_path, config)
    spy = SpyTransport()
    deps = AskDeps(
        store=_StaticStore(),
        engine=PolicyEngine(config),
        providers=_contained_registry(config, connection, project_id, remote_contained(spy)),
        scope=_scope(connection, project_id, "private-notes"),
        connection=connection,
        mode="fusion",
        fusion=FusionDeps(
            config=config.retrieval,
            signals={"lexical": _StaticSignal()},
            proof_units=ProofUnitsRepo(connection),
        ),
        jobs=JobsRepo(connection),
    )

    answer = ask("what is a limit?", deps=deps)

    assert isinstance(answer, AbstentionAnswer), (
        "the gate did not abstain, so this test is not covering the abstention path"
    )
    assert spy.calls == []


# --- Socratic ----------------------------------------------------------------


def test_socratic_hint_refuses_remote_transport(tmp_path: Path) -> None:
    """Sol P1 #2: Socratic guidance loads context and generates — gate it too."""
    from paper_rag.db import (
        JobsRepo,
        SocraticSessionsRepo,
        SocraticTurnsRepo,
        TechniqueCardsRepo,
    )
    from paper_rag.policy import PolicyEngine
    from paper_rag.retrieval import FusionDeps
    from paper_rag.socratic.contracts import HINT_PROMPT_VERSION
    from paper_rag.socratic.engine import SocraticDeps, start_session

    config = make_config(
        tmp_path,
        base_url="https://api.example.com/v1",
        retrieval_block=_fusion_retrieval_block(),
    )
    _db, connection, project_id = _database(tmp_path, config)
    spy = SpyTransport()
    scope = _scope(connection, project_id, "private-notes")
    proof_units = _seed_proof_unit(connection, project_id, scope, config)
    # The Socratic path validates the registry's prompt version before generating;
    # a mismatch aborts early and the zero-call assertion would prove nothing.
    registry = _contained_registry(
        config,
        connection,
        project_id,
        remote_contained(spy),
        prompt_version=HINT_PROMPT_VERSION,
    )
    deps = SocraticDeps(
        config=config,
        engine=PolicyEngine(config),
        provider_factory=lambda: registry,
        fusion=FusionDeps(
            config=config.retrieval,
            signals={"lexical": _StaticSignal(proof_id="proof-unit-1")},
            proof_units=proof_units,
        ),
        jobs=JobsRepo(connection),
        sessions=SocraticSessionsRepo(connection),
        turns=SocraticTurnsRepo(connection),
        proof_units=proof_units,
        cards=TechniqueCardsRepo(connection),
        project_id=project_id,
        scope=scope,
        connection=connection,
    )

    with pytest.raises(PaperRagError) as excinfo:
        start_session(
            "Every finite subgroup of the multiplicative group of a field is cyclic.",
            "I tried induction and got stuck.",
            deps=deps,
        )

    _assert_containment_refused(excinfo, "Socratic start_session")
    assert spy.calls == []


# --- loopback positive control through the same consumer ---------------------


def test_loopback_provider_reaches_transport_through_baseline_ask(tmp_path: Path) -> None:
    """A verified-loopback endpoint must still work through the real consumer.

    Containment blocks non-loopback sends; it must not disable local inference.
    Running this through ``ask()`` — not a bare wrapper call — is what proves the
    refusal above is about locality rather than the consumer being broken.
    """
    from paper_rag.core.ask import AskDeps, ask
    from paper_rag.db import JobsRepo
    from paper_rag.policy import PolicyEngine

    config = make_config(tmp_path, base_url="http://127.0.0.1:11434/v1")
    _db, connection, project_id = _database(tmp_path, config)
    inner = _LocalTransport()
    local = ContainedProvider(
        inner, provider_name="fake", is_local=True, remote_sends_allowed=False
    )
    deps = AskDeps(
        store=_StaticStore(),
        engine=PolicyEngine(config),
        providers=_contained_registry(config, connection, project_id, local),
        scope=_scope(connection, project_id, "public-papers"),
        connection=connection,
        top_k=3,
        jobs=JobsRepo(connection),
    )

    answer = ask("what is a limit?", deps=deps)

    assert answer.text == "(local answer)"
    assert len(inner.calls) == 1, "the loopback transport was not reached through ask()"


def test_proof_search_cannot_escape_through_a_raw_provider(
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Amendment 2: proof search must receive the contained provider, not a raw spy.

    ``ProofSearchEngine.search`` catches provider failures per depth and logs them
    rather than propagating, so the observable property is **not** an exception —
    it is that the inner transport recorded zero calls and no proof was produced.
    Asserting ``pytest.raises`` here would have been testing the engine's error
    handling, not containment.
    """
    from paper_rag.formalization import FakeLeanCompiler
    from paper_rag.formalization.search import ProofSearchEngine

    spy = SpyTransport()
    engine = ProofSearchEngine(
        compiler=FakeLeanCompiler(),
        provider=remote_contained(spy),
        model_id="fake/model",
        toolchain_id="test",
        max_depth=1,
    )
    with caplog.at_level("WARNING"):
        result = engine.search(
            "session-1",
            "theorem t : True := by sorry",
            statement_text="True",
        )

    assert spy.calls == [], "proof search reached the inner transport of a remote provider"
    assert not getattr(result, "verified", False), (
        "proof search reported a verified proof without ever reaching a transport"
    )
    assert any("containment-disabled" in record.message for record in caplog.records), (
        "the containment refusal was not what stopped proof search; some other failure "
        "masked it, so this test would not detect the gate being removed"
    )


# === Boundary D: untrusted PDF ingestion (amendment 3) =======================


def _upload_scope(app: Any, *, htmx: bool = False) -> dict[str, Any]:
    headers = [
        (b"host", b"testserver"),
        (b"content-type", b"multipart/form-data; boundary=BOUNDARY"),
        (b"content-length", b"999999"),
    ]
    if htmx:
        headers.append((b"hx-request", b"true"))
    return {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": "/papers/upload",
        "raw_path": b"/papers/upload",
        "root_path": "",
        "query_string": b"",
        "headers": headers,
        "client": ("127.0.0.1", 5555),
        "server": ("testserver", 80),
        "app": app,
    }


def _drive_asgi(app: Any, scope: dict[str, Any]) -> tuple[list[dict[str, Any]], list[int]]:
    """Call the ASGI app with a ``receive`` that records every invocation.

    The spy sits **outside the entire app**, so it observes the raw protocol
    callable. Zero invocations proves no layer — not the containment middleware,
    not CsrfMiddleware, not FastAPI's multipart parser — asked for a body byte.
    """
    receive_calls: list[int] = []
    sent: list[dict[str, Any]] = []

    async def spy_receive() -> dict[str, Any]:
        receive_calls.append(1)
        return {"type": "http.request", "body": b"x" * 4096, "more_body": False}

    async def send(message: dict[str, Any]) -> None:
        sent.append(message)

    asyncio.run(app(scope, spy_receive, send))
    return sent, receive_calls


@pytest.fixture
def containment_gui_deps(tmp_path: Path) -> Any:
    """Minimal GuiDeps whose config has PDF ingestion containment-disabled."""
    from paper_rag.core import DeterministicHashEmbedder, VectorStore
    from paper_rag.db import Database, ensure_bootstrap
    from paper_rag.gui import GuiDeps
    from paper_rag.policy import PolicyEngine
    from paper_rag.retrieval import (
        STATEMENTS_COLLECTION,
        TECHNIQUE_CARDS_COLLECTION,
        ChunkFtsIndex,
        EmbeddingIndex,
    )

    config = make_config(tmp_path, base_url="http://127.0.0.1:1/v1")
    database = Database(tmp_path / "data.sqlite3", check_same_thread=False)
    database.migrate()
    connection = database.connect()
    ids = ensure_bootstrap(connection, config)
    embedder = DeterministicHashEmbedder()
    return GuiDeps(
        config=config,
        engine=PolicyEngine(config),
        provider_factory=lambda *_a, **_k: MagicMock(),
        database=database,
        store=VectorStore(tmp_path / "chroma", embedder, fts=ChunkFtsIndex(connection)),
        statements_index=EmbeddingIndex(tmp_path / "chroma", embedder, STATEMENTS_COLLECTION),
        cards_index=EmbeddingIndex(tmp_path / "chroma", embedder, TECHNIQUE_CARDS_COLLECTION),
        project_id=str(ids["project_id"]),
    )


def test_pdf_upload_refused_before_a_single_body_byte_is_received(
    containment_gui_deps: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The core S01 property: zero receive() calls, zero parser calls, zero bytes."""
    from paper_rag.gui import create_app
    from paper_rag.gui.views import browse

    parser_calls: list[Any] = []

    def spy_parser(*args: Any, **kwargs: Any) -> Any:
        parser_calls.append(args)
        return MagicMock()

    monkeypatch.setattr(browse, "ingest_pdf", spy_parser)

    app = create_app(containment_gui_deps)
    sent, receive_calls = _drive_asgi(app, _upload_scope(app))

    assert receive_calls == [], (
        "the ASGI receive callable was invoked — some layer buffered the upload before "
        "the refusal. S01 requires refusal before the first receive()."
    )
    assert parser_calls == [], "the PDF parser ran despite the capability being disabled"
    start = next(m for m in sent if m["type"] == "http.response.start")
    assert start["status"] == 403, (
        f"expected a 403 refusal, got {start['status']}. A 500 means the middleware "
        "raised instead of owning its response (Sol amendment 3)."
    )
    body = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    assert b"containment-disabled" in body
    raw_dir = containment_gui_deps.config.paths.raw_pdfs
    assert not raw_dir.exists() or not any(raw_dir.iterdir()), (
        "an upload artefact was written to disk despite the refusal"
    )


def test_pdf_refusal_emits_an_htmx_targeted_fragment(containment_gui_deps: Any) -> None:
    """HTMX requests must get a swappable fragment, not a full page or a 500."""
    from paper_rag.gui import create_app

    app = create_app(containment_gui_deps)
    sent, receive_calls = _drive_asgi(app, _upload_scope(app, htmx=True))

    assert receive_calls == []
    start = next(m for m in sent if m["type"] == "http.response.start")
    assert start["status"] == 403
    headers = dict(start["headers"])
    assert headers.get(b"hx-retarget") == b"#main"
    body = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    assert b"canvas-content" in body
    assert b"<!doctype html>" not in body.lower(), "HTMX response must not be a full page"


def test_middleware_guarded_path_matches_the_real_upload_route() -> None:
    """A renamed route must fail here rather than silently un-gate the upload."""
    from paper_rag.gui.containment import PDF_UPLOAD_PATHS
    from paper_rag.gui.views.browse import router

    upload_paths = {
        route.path
        for route in router.routes
        if "POST" in getattr(route, "methods", set()) and "upload" in getattr(route, "path", "")
    }
    assert upload_paths == set(PDF_UPLOAD_PATHS), (
        f"router exposes {upload_paths} but the containment middleware guards "
        f"{set(PDF_UPLOAD_PATHS)}; the ASGI gate no longer covers the upload route"
    )


def test_cli_add_pdf_refuses_before_invoking_the_real_parser(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The real CLI command path keeps its parser spy (amendment 3)."""
    from paper_rag import cli

    parser_calls: list[Any] = []

    def spy_parser(*args: Any, **kwargs: Any) -> Any:
        parser_calls.append(args)
        return MagicMock()

    monkeypatch.setattr(cli, "ingest_pdf", spy_parser)

    runtime = MagicMock()
    runtime.config = make_config(tmp_path, base_url="http://127.0.0.1:1/v1")

    with pytest.raises(CapabilityDisabled):
        cli._add_one(runtime, FIXTURES / "category-theory.pdf", "default")
    assert parser_calls == [], "cli._add_one invoked the PDF parser despite the disabled gate"


# === Boundary E: real Lean execution =========================================


def test_gui_lean_compiler_refuses_before_constructing_a_subprocess_compiler(
    containment_gui_deps: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Observe the real construction seam, not the gate helper."""
    from paper_rag.gui import deps as gui_deps_module

    constructions: list[Any] = []

    class SpyCompiler:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            constructions.append(args)

    monkeypatch.setattr(gui_deps_module, "SubprocessLeanCompiler", SpyCompiler)

    launches: list[Any] = []

    def spy_launch(*args: Any, **kwargs: Any) -> Any:
        launches.append(args)
        return MagicMock()

    monkeypatch.setattr("subprocess.Popen", spy_launch)
    monkeypatch.setattr("subprocess.run", spy_launch)

    with pytest.raises(CapabilityDisabled):
        containment_gui_deps.lean_compiler()
    assert constructions == [], "a SubprocessLeanCompiler was constructed despite the gate"
    assert launches == [], "a host process was launched despite the gate"


def test_cli_lean_compiler_refuses_before_constructing_a_subprocess_compiler(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The **CLI** construction site, distinct from ``GuiDeps.lean_compiler()``.

    ``gui/deps.py`` and ``cli.py`` are the two production sites that build a real
    ``SubprocessLeanCompiler``; the previous suite covered only the first.
    ``lean_project_dir`` is set so the refusal cannot be the pre-existing
    "project dir not configured" error masquerading as containment.
    """
    from paper_rag import cli

    lean_dir = tmp_path / "lean-project"
    lean_dir.mkdir()
    config = make_config(tmp_path, base_url="http://127.0.0.1:1/v1")
    config = config.model_copy(
        update={
            "formalization": config.formalization.model_copy(update={"lean_project_dir": lean_dir})
        }
    )
    assert config.formalization.lean_project_dir is not None, (
        "lean_project_dir must be set, or this test cannot distinguish the S01 gate "
        "from LeanProjectNotConfigured"
    )

    constructions: list[Any] = []

    class SpyCompiler:
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            constructions.append(args)

    monkeypatch.setattr(cli, "SubprocessLeanCompiler", SpyCompiler)

    launches: list[Any] = []

    def spy_launch(*args: Any, **kwargs: Any) -> Any:
        launches.append(args)
        return MagicMock()

    monkeypatch.setattr("subprocess.Popen", spy_launch)
    monkeypatch.setattr("subprocess.run", spy_launch)

    with pytest.raises(CapabilityDisabled):
        cli._lean_compiler(config)

    assert constructions == [], "cli._lean_compiler constructed a SubprocessLeanCompiler"
    assert launches == [], "cli._lean_compiler launched a host process"


def test_fake_lean_compiler_remains_available() -> None:
    """The gate must not break deterministic fakes (S01 compatibility requirement)."""
    from paper_rag.formalization import FakeLeanCompiler

    assert FakeLeanCompiler() is not None


# === Boundary F: honest UI egress language (P1 #5) ===========================


def test_ui_does_not_claim_private_for_a_keyless_remote_endpoint(tmp_path: Path) -> None:
    """The adversarial case Sol named: keyless provider on a public HTTPS URL."""
    from paper_rag.gui import create_app

    config = make_config(tmp_path, base_url="https://api.example.com/v1", requires_api_key=False)
    deps = MagicMock()
    deps.config = config
    app = create_app(deps)
    globals_ = app.state.templates.env.globals
    assert globals_["gui_remote_egress_possible"] is True, (
        "a keyless non-loopback endpoint was labelled local — this is Sol's P1 #5"
    )


def test_ui_egress_language_covers_non_ask_tasks(tmp_path: Path) -> None:
    """A remote proof_guidance chain must flip the label even if ask is local."""
    from paper_rag.gui import create_app

    path = tmp_path / "config.yaml"
    path.write_text(
        f"""
providers:
  near: {{type: openai-compatible, base_url: http://127.0.0.1:11434/v1, requires_api_key: false}}
  far: {{type: openai-compatible, base_url: https://api.example.com/v1, requires_api_key: false}}
models:
  near/model: {{provider: near, retention_class: local-only}}
  far/model: {{provider: far, retention_class: local-only}}
tasks:
  ask: {{models: [near/model]}}
  proof_guidance: {{models: [far/model]}}
  formalization: {{models: [near/model], require_tool_execution: false}}
  evaluation: {{fallback_disabled: true}}
chunking: {{size: 220, overlap: 30}}
retrieval: {{top_k: 5, embedder: test-hash}}
paths:
  db: {tmp_path / "d.sqlite3"}
  chroma: {tmp_path / "chroma"}
  raw_pdfs: {tmp_path / "raw"}
  golden: {tmp_path / "golden"}
  reports: {tmp_path / "reports"}
""",
        encoding="utf-8",
    )
    deps = MagicMock()
    deps.config = AppConfig.load(path, env={})
    app = create_app(deps)
    globals_ = app.state.templates.env.globals
    assert globals_["gui_remote_egress_possible"] is True
    assert "proof_guidance" in globals_["gui_remote_egress_tasks"], (
        "the label ignored a remote non-ask task chain (Sol P1 #5)"
    )
    assert "ask" not in globals_["gui_remote_egress_tasks"]


def test_ui_egress_language_covers_segmentation_and_technique_cards(tmp_path: Path) -> None:
    """The omission Sol found on re-review: non-conversational chains still egress.

    With ask/proof_guidance/formalization all loopback but ``segmentation`` and
    ``technique_cards`` pointed at a public endpoint, the old hand-written task
    tuple rendered "Private to this machine" while paper text could leave the
    machine. The label is now derived from every configured chain.
    """
    from paper_rag.gui import create_app

    path = tmp_path / "config.yaml"
    path.write_text(
        f"""
providers:
  near: {{type: openai-compatible, base_url: http://127.0.0.1:11434/v1, requires_api_key: false}}
  far: {{type: openai-compatible, base_url: https://api.example.com/v1, requires_api_key: false}}
models:
  near/model: {{provider: near, retention_class: local-only}}
  far/model: {{provider: far, retention_class: local-only}}
tasks:
  ask: {{models: [near/model]}}
  proof_guidance: {{models: [near/model]}}
  formalization: {{models: [near/model], require_tool_execution: false}}
  segmentation: {{models: [far/model]}}
  technique_cards: {{models: [far/model]}}
  evaluation: {{fallback_disabled: true}}
chunking: {{size: 220, overlap: 30}}
retrieval: {{top_k: 5, embedder: test-hash}}
paths:
  db: {tmp_path / "d.sqlite3"}
  chroma: {tmp_path / "chroma"}
  raw_pdfs: {tmp_path / "raw"}
  golden: {tmp_path / "golden"}
  reports: {tmp_path / "reports"}
""",
        encoding="utf-8",
    )
    deps = MagicMock()
    deps.config = AppConfig.load(path, env={})
    app = create_app(deps)
    globals_ = app.state.templates.env.globals

    assert globals_["gui_remote_egress_possible"] is True, (
        "remote segmentation/technique_cards chains were ignored, so the sidebar "
        "would falsely claim the workspace is private"
    )
    assert set(globals_["gui_remote_egress_tasks"]) == {"segmentation", "technique_cards"}


def test_ui_egress_label_considers_every_configured_task(tmp_path: Path) -> None:
    """Guard against the allowlist regressing: the check must be config-derived.

    Any task carrying a routable model chain must be considered. Pinning this
    stops a future edit from reintroducing a hand-maintained subset.
    """
    from paper_rag.gui import create_app

    config = make_config(tmp_path, base_url="https://api.example.com/v1")
    deps = MagicMock()
    deps.config = config
    app = create_app(deps)
    considered = set(app.state.templates.env.globals["gui_remote_egress_tasks"])
    routable = {name for name, task in config.tasks.items() if list(task.models)}
    assert considered == routable, (
        f"tasks with model chains {sorted(routable)} but only {sorted(considered)} were "
        "reported remote; the label is not derived from the full task set"
    )


def test_ui_claims_private_only_when_every_chain_is_loopback(tmp_path: Path) -> None:
    from paper_rag.gui import create_app

    config = make_config(tmp_path, base_url="http://127.0.0.1:11434/v1")
    deps = MagicMock()
    deps.config = config
    app = create_app(deps)
    assert app.state.templates.env.globals["gui_remote_egress_possible"] is False


# === Boundary G: redirect and environment-proxy escape (amendment 4) =========


def test_hardened_http_client_disables_redirects_and_environment_proxies() -> None:
    """A loopback base_url must not egress via 302 or HTTP_PROXY."""
    from paper_rag.providers import build_hardened_http_client

    client = build_hardened_http_client()
    try:
        assert client.follow_redirects is False, (
            "redirect following is enabled; a loopback endpoint could 302 to a public host"
        )
        assert client.trust_env is False, (
            "trust_env is enabled; HTTP_PROXY could become the real peer for a "
            "nominally loopback URL"
        )
    finally:
        client.close()


def test_built_clients_receive_the_hardened_http_client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The seam must actually pass the hardened client into the SDK constructor."""
    import paper_rag.providers.openai_compatible as oc

    captured: dict[str, Any] = {}

    def fake_openai(**kwargs: Any) -> Any:
        captured.update(kwargs)
        return MagicMock()

    monkeypatch.setattr(oc.openai, "OpenAI", fake_openai)
    config = make_config(tmp_path, base_url="http://127.0.0.1:11434/v1")
    build_provider_clients(config, env={})

    assert "http_client" in captured, "the SDK was constructed without the hardened http client"
    assert captured["http_client"].follow_redirects is False
    assert captured["http_client"].trust_env is False


# === Boundary H: production config cannot lift a gate ========================


@pytest.mark.parametrize(
    "field",
    ["remote_rag_generation", "real_lean_execution", "untrusted_pdf_ingestion"],
)
def test_capability_cannot_be_enabled_through_validated_yaml(tmp_path: Path, field: str) -> None:
    """Literal[False] makes 'enabled' un-validatable in production YAML (Sol P1 #4)."""
    path = tmp_path / "config.yaml"
    path.write_text(
        _config_yaml(tmp_path, base_url="http://127.0.0.1:1/v1")
        + f"capabilities:\n  {field}: true\n",
        encoding="utf-8",
    )
    with pytest.raises(Exception):  # noqa: B017 - pydantic/loader wrapping varies
        AppConfig.load(path, env={})


def test_production_config_yaml_does_not_enable_any_capability() -> None:
    """The shipped config.yaml must not set a capability at all."""
    import yaml

    config_path = Path(__file__).resolve().parents[1] / "config.yaml"
    loaded = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    capabilities = loaded.get("capabilities") or {}
    assert all(value is False for value in capabilities.values()), (
        f"production config.yaml enables a containment-disabled capability: {capabilities}"
    )
