import ast
from pathlib import Path


def test_provider_sdks_are_not_imported_outside_provider_package() -> None:
    source = Path(__file__).resolve().parents[1] / "src" / "paper_rag"
    violations: list[str] = []
    for path in source.rglob("*.py"):
        if "providers" in path.parts:
            continue
        text = path.read_text(encoding="utf-8")
        if "import anthropic" in text or "import openai" in text:
            violations.append(str(path.relative_to(source)))
    assert violations == []


def test_library_code_does_not_print_outside_cli() -> None:
    source = Path(__file__).resolve().parents[1] / "src" / "paper_rag"
    violations: list[str] = []
    for path in source.rglob("*.py"):
        if path.name == "cli.py":
            continue
        if "print(" in path.read_text(encoding="utf-8"):
            violations.append(str(path.relative_to(source)))
    assert violations == []


def test_retrieval_package_is_local_only() -> None:
    retrieval = Path(__file__).resolve().parents[1] / "src" / "paper_rag" / "retrieval"
    violations: list[str] = []
    for path in retrieval.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        if "paper_rag.providers" in text or "paper_rag.policy" in text:
            violations.append(path.name)
    assert violations == []


def test_socratic_package_never_imports_provider_clients_directly() -> None:
    socratic = Path(__file__).resolve().parents[1] / "src" / "paper_rag" / "socratic"
    banned = (
        "paper_rag.providers.anthropic_client",
        "paper_rag.providers.openai_compatible",
        "build_provider_clients",
        "AnthropicMessagesProvider",
        "OpenAICompatibleProvider",
    )
    violations: list[str] = []
    for path in socratic.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        if any(value in text for value in banned):
            violations.append(path.name)
    assert violations == []


def test_formalization_package_never_imports_provider_clients_directly() -> None:
    formalization = Path(__file__).resolve().parents[1] / "src" / "paper_rag" / "formalization"
    banned = (
        "paper_rag.providers.anthropic_client",
        "paper_rag.providers.openai_compatible",
        "build_provider_clients",
        "AnthropicMessagesProvider",
        "OpenAICompatibleProvider",
    )
    violations: list[str] = []
    for path in formalization.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        if any(value in text for value in banned):
            violations.append(path.name)
    assert violations == []


def test_formalization_package_never_reaches_a_proof_verification_status() -> None:
    """PR-4 must never introduce a code path that produces a PROOF_* VerificationStatus
    (spec §4.1); that begins in a later PR. Guards against a literal status string leaking
    into the formalization package outside of imported enum member references."""
    formalization = Path(__file__).resolve().parents[1] / "src" / "paper_rag" / "formalization"
    banned = ("PROOF_GENERATED", "PROOF_COMPILED", "PROOF_AUDITED", "PROOF_VERIFIED")
    violations: list[str] = []
    for path in formalization.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        if any(value in text for value in banned):
            violations.append(path.name)
    assert violations == []


def test_untrusted_lean_process_execution_is_confined_to_sandbox_module() -> None:
    source = Path(__file__).resolve().parents[1] / "src" / "paper_rag"
    targets = (
        list((source / "formalization").rglob("*.py"))
        + [source / "cli.py"]
        + list((source / "gui").rglob("*.py"))
    )
    violations: list[str] = []
    for path in targets:
        if path.name == "sandbox.py":
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        imports_subprocess = any(
            (
                isinstance(node, ast.Import)
                and any(alias.name == "subprocess" for alias in node.names)
            )
            or (isinstance(node, ast.ImportFrom) and node.module == "subprocess")
            for node in ast.walk(tree)
        )
        direct_os_execution = any(
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and isinstance(node.func.value, ast.Name)
            and node.func.value.id == "os"
            and node.func.attr in {"system", "popen", "spawnl", "spawnv"}
            for node in ast.walk(tree)
        )
        if imports_subprocess or direct_os_execution:
            violations.append(str(path.relative_to(source)))
    assert violations == []


def test_gui_package_never_imports_provider_clients_directly() -> None:
    """ADR-040: the GUI is a thin adapter; it must not import provider SDK clients or the
    provider-construction helper. ``ProviderRegistry`` (the type) and the injected
    ``provider_factory`` are the only seams."""
    gui = Path(__file__).resolve().parents[1] / "src" / "paper_rag" / "gui"
    banned = (
        "paper_rag.providers.anthropic_client",
        "paper_rag.providers.openai_compatible",
        "build_provider_clients",
        "AnthropicMessagesProvider",
        "OpenAICompatibleProvider",
        "import anthropic",
        "import openai",
    )
    violations: list[str] = []
    for path in gui.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        if any(value in text for value in banned):
            violations.append(path.name)
    assert violations == []


def test_gui_package_never_reaches_a_proof_verification_status() -> None:
    """ADR-040: the GUI must never emit a PROOF_* status (spec §4.1); proof verification
    is a later PR. Guards against a literal status string leaking into the gui package."""
    gui = Path(__file__).resolve().parents[1] / "src" / "paper_rag" / "gui"
    banned = ("PROOF_GENERATED", "PROOF_COMPILED", "PROOF_AUDITED", "PROOF_VERIFIED")
    violations: list[str] = []
    for path in gui.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        if any(value in text for value in banned):
            violations.append(path.name)
    assert violations == []


def test_gui_get_handlers_do_not_generate_or_compile() -> None:
    """ADR-039: GET route handlers must not call generation, engine step, or compile
    functions. Every state-changing or cost-incurring action is a POST behind preview→
    confirm. This AST test scans gui/views/*.py and flags banned calls inside functions
    decorated with ``@router.get(...)``.
    """
    views = Path(__file__).resolve().parents[1] / "src" / "paper_rag" / "gui" / "views"
    banned_calls = {
        "generate_with_policy",
        "ask",
        "request_hint",
        "start_session",
        "mark_unblocked",
        "start_formalization",
        "confirm_interpretation",
        "generate_statement",
        "elaborate_statement",
        "preview_generation",
    }
    banned_attributes = {
        "compile",
        "lean_compiler",
        "provider_factory",
        "ask_deps",
        "socratic_deps",
        "formalization_deps",
    }
    violations: list[str] = []

    for path in views.glob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.FunctionDef):
                continue
            # Check if this function is decorated with @router.get(...)
            is_get_handler = False
            for decorator in node.decorator_list:
                if (
                    isinstance(decorator, ast.Call)
                    and isinstance(decorator.func, ast.Attribute)
                    and isinstance(decorator.func.value, ast.Name)
                    and decorator.func.value.id == "router"
                    and decorator.func.attr == "get"
                ):
                    is_get_handler = True
                    break
            if not is_get_handler:
                continue
            # Scan the GET handler body for banned calls
            for inner in ast.walk(node):
                if isinstance(inner, ast.Call):
                    # Direct name calls: ask(...), generate_with_policy(...)
                    if isinstance(inner.func, ast.Name) and inner.func.id in banned_calls:
                        violations.append(
                            f"{path.name}:{node.name}() calls {inner.func.id}() — "
                            "generation is forbidden in GET handlers (ADR-039)"
                        )
                    # Method calls: deps.compile(...), deps.lean_compiler(), etc.
                    if (
                        isinstance(inner.func, ast.Attribute)
                        and inner.func.attr in banned_attributes
                    ):
                        violations.append(
                            f"{path.name}:{node.name}() calls .{inner.func.attr}() — "
                            "engine/compiler/provider seams are forbidden in GET handlers (ADR-039)"
                        )
    assert violations == [], "GET handlers must not generate or compile:\n" + "\n".join(violations)


def test_formalization_schema_cannot_persist_proof_statuses() -> None:
    migration = (
        Path(__file__).resolve().parents[1] / "migrations" / "0006_formalization.sql"
    ).read_text(encoding="utf-8")
    forbidden_sql_literals = (
        "'PROOF_GENERATED'",
        "'PROOF_COMPILED'",
        "'PROOF_AUDITED'",
        "'PROOF_VERIFIED'",
    )
    assert all(value not in migration for value in forbidden_sql_literals)
    assert "'STATEMENT_ELABORATED'" in migration
