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
