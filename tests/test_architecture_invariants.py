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
