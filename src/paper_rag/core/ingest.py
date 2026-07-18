"""Local PDF ingestion using pypdf; no OCR and no silent truncation."""

from __future__ import annotations

import hashlib
import io
from pathlib import Path

from pypdf import PdfReader

from paper_rag.core.models import Paper
from paper_rag.errors import IngestError


def _authors(raw: str | None) -> list[str]:
    if not raw:
        return []
    separator = ";" if ";" in raw else ","
    return [part.strip() for part in raw.split(separator) if part.strip()]


def ingest_pdf(path: Path) -> Paper:
    """Read every text page and derive stable content-addressed identifiers."""
    resolved = path.expanduser().resolve()
    if not resolved.is_file():
        raise IngestError(f"PDF not found: {path}")
    if resolved.suffix.lower() != ".pdf":
        raise IngestError(f"expected a .pdf file: {path}")
    try:
        data = resolved.read_bytes()
        reader = PdfReader(io.BytesIO(data))
        pages = [(page.extract_text() or "").strip() for page in reader.pages]
    except Exception as exc:  # noqa: BLE001 - pypdf boundary
        raise IngestError(f"could not read PDF {path}: {exc}") from exc
    if not pages:
        raise IngestError(f"PDF contains no pages: {path}")
    text = "\n\n".join(page for page in pages if page)
    if not text.strip():
        raise IngestError(f"PDF contains no extractable text (OCR is out of scope): {path}")
    digest = hashlib.sha256(data).hexdigest()
    metadata = reader.metadata
    title = (getattr(metadata, "title", None) or resolved.stem).strip()
    author_text = getattr(metadata, "author", None)
    return Paper(
        id=digest[:16],
        title=title,
        authors=_authors(author_text),
        text=text,
        source_path=resolved,
        content_hash=digest,
        page_count=len(pages),
    )
