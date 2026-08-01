"""S02A — Chroma runs embedded, or the advisory exception is void (ADR-041).

`security/advisory-exceptions.yaml` accepts **CVE-2026-45829** on the stated
ground that Chroma is reachable only as an embedded ``PersistentClient``: no
server is started, no HTTP API is exposed, and the vulnerable surface is
therefore not reachable in this deployment.

That sentence is a *claim about the code*. An accepted CVE whose justifying
invariant is enforced only by a paragraph decays the moment someone adds
``chromadb.HttpClient`` — and it decays silently, because the exception file
still reads as though the reasoning holds. This module makes the claim checkable:
if the invariant breaks, the build goes red **here**, rather than the advisory
quietly becoming a lie.

`tests/test_advisory_exceptions.py` closes the loop from the other direction: it
asserts that every invariant named in the exceptions file resolves to a test file
that exists, so an exception cannot cite an enforcer that was deleted.

Parsed with ``ast`` and **resolved through import aliases**, so a violation cannot
hide behind a comment, a docstring, ``import chromadb as db``, or
``from chromadb import HttpClient``. The first draft of this module matched only
``chromadb.<Factory>(...)`` on the literal module name; both alias forms defeated
it while the test stayed green, which is the precise failure mode a guard like
this exists to prevent.
"""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

pytestmark = pytest.mark.security_regression

REPO_ROOT = Path(__file__).resolve().parents[1]
SCANNED_ROOTS = (REPO_ROOT / "src", REPO_ROOT / "tools")

# The only Chroma client this project may construct. Everything else in Chroma's
# public constructor surface either talks to a server or is a non-persistent mode
# the embedded-only claim does not cover.
ALLOWED_CLIENT_FACTORY = "PersistentClient"
CLIENT_FACTORIES = frozenset(
    {
        "PersistentClient",
        "Client",
        "EphemeralClient",
        "HttpClient",
        "AsyncHttpClient",
        "CloudClient",
    }
)

# Importing any of these pulls in the server/HTTP application itself, which is the
# surface CVE-2026-45829 concerns.
BANNED_MODULE_PREFIXES = (
    "chromadb.server",
    "chromadb.app",
    "chromadb.api.fastapi",
    "chromadb.cli",
)


def _python_files() -> list[Path]:
    files: list[Path] = []
    for root in SCANNED_ROOTS:
        if root.is_dir():
            files.extend(sorted(root.rglob("*.py")))
    return files


def _parse(path: Path) -> ast.Module:
    return ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


def _module_is_banned(module: str) -> bool:
    return any(module == p or module.startswith(p + ".") for p in BANNED_MODULE_PREFIXES)


def _chroma_bindings(tree: ast.Module) -> tuple[set[str], dict[str, str]]:
    """Resolve local names that reach Chroma.

    Returns ``(module_aliases, factory_bindings)`` where ``module_aliases`` are
    local names bound to the ``chromadb`` module and ``factory_bindings`` maps a
    local name to the client factory it was imported as.
    """
    module_aliases: set[str] = set()
    factory_bindings: dict[str, str] = {}

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                root = alias.name.split(".")[0]
                if root != "chromadb":
                    continue
                # `import chromadb.api` binds the top-level name `chromadb`;
                # `import chromadb as db` binds `db`.
                module_aliases.add(alias.asname or root)
        elif isinstance(node, ast.ImportFrom):
            if (node.module or "") != "chromadb":
                continue
            for alias in node.names:
                if alias.name in CLIENT_FACTORIES:
                    factory_bindings[alias.asname or alias.name] = alias.name

    return module_aliases, factory_bindings


def _client_factory_uses(path: Path) -> list[tuple[int, str]]:
    """Every Chroma client factory this file imports or calls, as ``(line, name)``."""
    tree = _parse(path)
    module_aliases, factory_bindings = _chroma_bindings(tree)
    uses: list[tuple[int, str]] = []

    # A banned factory imported by name is a violation whether or not it is called:
    # the import is what makes it reachable.
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and (node.module or "") == "chromadb":
            for alias in node.names:
                if alias.name in CLIENT_FACTORIES:
                    uses.append((node.lineno, alias.name))

    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if isinstance(func, ast.Attribute):
            owner = func.value
            if (
                isinstance(owner, ast.Name)
                and owner.id in module_aliases
                and func.attr in CLIENT_FACTORIES
            ):
                uses.append((node.lineno, func.attr))
        elif isinstance(func, ast.Name) and func.id in factory_bindings:
            uses.append((node.lineno, factory_bindings[func.id]))

    return uses


def test_no_chroma_server_or_http_api_is_imported() -> None:
    """No module may import Chroma's server, HTTP app, or CLI entry points."""
    violations: list[str] = []
    for path in _python_files():
        rel = path.relative_to(REPO_ROOT)
        for node in ast.walk(_parse(path)):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if _module_is_banned(alias.name):
                        violations.append(f"{rel}:{node.lineno} import {alias.name}")
            elif isinstance(node, ast.ImportFrom):
                if _module_is_banned(node.module or ""):
                    violations.append(f"{rel}:{node.lineno} from {node.module} import ...")

    assert violations == [], (
        "Chroma server/API modules are imported, so the embedded-only premise of the "
        f"CVE-2026-45829 exception no longer holds: {violations}. Either remove the "
        "import or withdraw the exception in security/advisory-exceptions.yaml."
    )


def test_persistent_client_is_the_only_chroma_client_used() -> None:
    """``chromadb.PersistentClient`` is the sole reachable mode.

    ``HttpClient``/``AsyncHttpClient``/``CloudClient`` would make the vulnerable
    server surface reachable; ``Client``/``EphemeralClient`` are not persistent and
    fall outside what the exception's stated invariant covers. Either way the
    accepted advisory would no longer describe this deployment.
    """
    violations: list[str] = []
    for path in _python_files():
        rel = path.relative_to(REPO_ROOT)
        violations.extend(
            f"{rel}:{line} {factory}"
            for line, factory in _client_factory_uses(path)
            if factory != ALLOWED_CLIENT_FACTORY
        )

    assert violations == [], (
        f"non-embedded Chroma clients are reachable: {violations}. The CVE-2026-45829 "
        "exception is conditional on PersistentClient being the sole reachable mode; "
        "this breaks that condition."
    )


def test_the_invariant_is_actually_exercised_by_production_code() -> None:
    """Guard the guard: the two tests above must have something to find.

    If Chroma stopped being used — or were reached through an indirection this
    module does not parse — both tests above would pass vacuously while proving
    nothing. This asserts the embedded client really is constructed in ``src/``, so
    a green result means "checked", not "found nothing to check".
    """
    found = [
        f"{path.relative_to(REPO_ROOT)}:{line}"
        for path in sorted((REPO_ROOT / "src").rglob("*.py"))
        for line, factory in _client_factory_uses(path)
        if factory == ALLOWED_CLIENT_FACTORY
    ]
    assert found, (
        "no chromadb.PersistentClient use found in src/. Either Chroma is no longer "
        "used — in which case CVE-2026-45829 needs no exception and the entry should "
        "be removed — or it is now reached through an indirection this architecture "
        "test does not parse, in which case the test must be updated before it can be "
        "trusted."
    )


# --- the detector must actually detect ----------------------------------------
# Sol's S01 finding, generalised: a scanner asserted against only compliant code
# proves nothing about what it would catch. These drive the resolver over
# synthetic violations, including the two alias forms that defeated the first
# draft of this module.


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("import chromadb\nc = chromadb.HttpClient(host='h')\n", "HttpClient"),
        ("import chromadb as db\nc = db.HttpClient(host='h')\n", "HttpClient"),
        ("from chromadb import HttpClient\nc = HttpClient()\n", "HttpClient"),
        ("from chromadb import HttpClient as HC\nc = HC()\n", "HttpClient"),
        ("import chromadb\nc = chromadb.AsyncHttpClient()\n", "AsyncHttpClient"),
        ("import chromadb\nc = chromadb.EphemeralClient()\n", "EphemeralClient"),
        ("from chromadb import CloudClient\n", "CloudClient"),  # import alone is enough
    ],
)
def test_detector_catches_non_embedded_usage(source: str, expected: str, tmp_path: Path) -> None:
    sample = tmp_path / "sample.py"
    sample.write_text(source, encoding="utf-8")
    factories = {factory for _line, factory in _client_factory_uses(sample)}
    assert expected in factories, f"detector missed {expected} in:\n{source}"


@pytest.mark.parametrize(
    "source",
    [
        "import chromadb\nc = chromadb.PersistentClient(path='p')\n",
        "import chromadb as db\nc = db.PersistentClient(path='p')\n",
        "from chromadb import PersistentClient\nc = PersistentClient(path='p')\n",
        # Unrelated objects that merely share a method name must not trip it.
        "import other\nc = other.Client()\n",
        "self.HttpClient = 1\n",
    ],
)
def test_detector_does_not_flag_compliant_or_unrelated_code(source: str, tmp_path: Path) -> None:
    sample = tmp_path / "sample.py"
    sample.write_text(source, encoding="utf-8")
    offending = [f for _line, f in _client_factory_uses(sample) if f != ALLOWED_CLIENT_FACTORY]
    assert offending == [], f"false positive {offending} in:\n{source}"
