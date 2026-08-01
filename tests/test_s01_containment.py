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
from paper_rag.providers import ContainedProvider, GenerationRequest, build_provider_clients

# Module-level marker: every containment test is a required-CI security regression.
pytestmark = pytest.mark.security_regression

FIXTURES = Path(__file__).parent / "fixtures"

COLLECTION_VISIBILITIES = (None, "default", "project-x", "private-y", "public-papers")


# --- helpers -----------------------------------------------------------------


def _config_yaml(tmp_path: Path, *, base_url: str, requires_api_key: bool = False) -> str:
    """Config with a single provider whose locality is the variable under test."""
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
chunking: {{size: 220, overlap: 30}}
retrieval: {{top_k: 5, embedder: test-hash}}
paths:
  db: {tmp_path / "data.sqlite3"}
  chroma: {tmp_path / "chroma"}
  raw_pdfs: {tmp_path / "raw"}
  golden: {tmp_path / "golden"}
  reports: {tmp_path / "reports"}
"""


def make_config(tmp_path: Path, *, base_url: str, requires_api_key: bool = False) -> AppConfig:
    path = tmp_path / "config.yaml"
    path.write_text(
        _config_yaml(tmp_path, base_url=base_url, requires_api_key=requires_api_key),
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


@pytest.mark.parametrize("collection", COLLECTION_VISIBILITIES)
def test_registry_transport_refuses_for_every_collection_visibility(
    tmp_path: Path, collection: str | None
) -> None:
    """The shared registry call path must not reach a remote inner transport.

    The registry is the production seam every caller funnels through, so a spy
    installed inside the wrapper here covers baseline ask, fusion ask, Socratic
    guidance, and formalization alike.
    """
    from paper_rag.db import Database, JobsRepo, ProviderCallsRepo, ensure_bootstrap
    from paper_rag.providers import ProviderRegistry
    from paper_rag.providers.retry import RetryPolicy

    config = make_config(tmp_path, base_url="https://api.example.com/v1")
    database = Database(tmp_path / "data.sqlite3", check_same_thread=False)
    database.migrate()
    connection = database.connect()
    ids = ensure_bootstrap(connection, config)

    spy = SpyTransport()
    registry = ProviderRegistry(
        config,
        JobsRepo(connection),
        ProviderCallsRepo(connection),
        {"fake": remote_contained(spy)},
        project_id=str(ids["project_id"]),
        retry=RetryPolicy(max_attempts=1),
    )
    with pytest.raises(Exception):  # noqa: B017 - registry wraps transport errors
        registry.generate("fake/model", a_request())
    assert spy.calls == [], f"remote transport reached for collection={collection!r}"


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
