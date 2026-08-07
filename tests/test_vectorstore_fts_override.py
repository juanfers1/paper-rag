"""S07 — VectorStore.add_chunks gains a per-call ``fts`` override (ADR-043).

The GUI's singleton wiring used to bind one long-lived ``ChunkFtsIndex(connection)``
into ``VectorStore`` for the life of the process (``gui/app.py::_build_deps``). S07
removes that: the GUI's ``store`` is built with no bound fts sink, and each write path
passes a request-scoped ``ChunkFtsIndex(conn)`` explicitly per call. The constructor
``fts=`` binding stays available (unchanged) for the CLI's naturally single-connection,
single-invocation ``Runtime`` and for existing tests that rely on it.

Red-first: ``add_chunks`` has no ``fts`` parameter yet, so passing one is a
``TypeError`` against pre-fix code.
"""

from __future__ import annotations

from pathlib import Path

from paper_rag.core import DeterministicHashEmbedder, VectorStore, chunk_paper, ingest_pdf
from paper_rag.config import ChunkingConfig
from paper_rag.db import Database
from paper_rag.retrieval import ChunkFtsIndex

FIXTURES = Path(__file__).parent / "fixtures"
CHUNKING = ChunkingConfig(size=220, overlap=30)


def test_add_chunks_accepts_a_per_call_fts_override_with_no_bound_sink(
    tmp_path: Path,
) -> None:
    database = Database(tmp_path / "t.sqlite3")
    database.migrate()
    with database.connection() as conn:
        index = ChunkFtsIndex(conn)
        # No fts bound at construction -- mirrors the new GUI wiring.
        store = VectorStore(tmp_path / "chroma", DeterministicHashEmbedder(), fts=None)
        paper = ingest_pdf(FIXTURES / "category-theory.pdf")
        chunks = chunk_paper(paper, CHUNKING)
        report = store.add_chunks(chunks, fts=index)
        assert report.added == len(chunks)
        assert index.count() == len(chunks)


def test_add_chunks_with_no_override_and_no_bound_sink_skips_lexical_indexing(
    tmp_path: Path,
) -> None:
    store = VectorStore(tmp_path / "chroma", DeterministicHashEmbedder(), fts=None)
    paper = ingest_pdf(FIXTURES / "category-theory.pdf")
    chunks = chunk_paper(paper, CHUNKING)
    report = store.add_chunks(chunks)
    assert report.added == len(chunks)
