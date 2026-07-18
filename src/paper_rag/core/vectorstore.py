"""Persistent Chroma store with explicit local embeddings and idempotent IDs."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, TypedDict, cast

import chromadb

from paper_rag.core.embeddings import Embedder
from paper_rag.core.models import AddReport, Chunk, Hit, PaperSummary


class _PaperAccumulator(TypedDict):
    title: str
    authors: list[str]
    chunks: int


def _as_int(value: object, default: int = 0) -> int:
    if isinstance(value, (str, int, float)):
        return int(value)
    return default


def _as_float(value: object, default: float = 0.0) -> float:
    if isinstance(value, (str, int, float)):
        return float(value)
    return default


def _decode_authors(value: object) -> list[str]:
    if not isinstance(value, str):
        return []
    try:
        decoded = json.loads(value)
    except json.JSONDecodeError:
        return []
    return [str(author) for author in decoded] if isinstance(decoded, list) else []


class VectorStore:
    def __init__(
        self,
        path: Path,
        embedder: Embedder,
        *,
        collection_name: str = "papers",
    ):
        path.mkdir(parents=True, exist_ok=True)
        self._embedder = embedder
        self._client = chromadb.PersistentClient(path=str(path))
        self._collection = self._client.get_or_create_collection(
            name=collection_name,
            metadata={"hnsw:space": "cosine"},
        )

    def add_chunks(self, chunks: list[Chunk]) -> AddReport:
        if not chunks:
            return AddReport(requested=0, added=0, existing=0)
        ids = [chunk.id for chunk in chunks]
        existing = set(self._collection.get(ids=ids, include=[])["ids"])
        new_chunks = [chunk for chunk in chunks if chunk.id not in existing]
        if new_chunks:
            self._collection.add(
                ids=[chunk.id for chunk in new_chunks],
                documents=[chunk.text for chunk in new_chunks],
                embeddings=cast(
                    Any,
                    self._embedder.embed_documents([chunk.text for chunk in new_chunks]),
                ),
                metadatas=[
                    {
                        "paper_id": chunk.paper_id,
                        "title": chunk.title,
                        "authors_json": json.dumps(chunk.authors, ensure_ascii=False),
                        "chunk_index": chunk.chunk_index,
                        "start_index": chunk.start_index,
                        "source_path": str(chunk.source_path),
                        "content_hash": chunk.content_hash,
                        "parser_version": chunk.parser_version,
                    }
                    for chunk in new_chunks
                ],
            )
        return AddReport(
            requested=len(chunks),
            added=len(new_chunks),
            existing=len(chunks) - len(new_chunks),
            added_ids=[chunk.id for chunk in new_chunks],
        )

    def query(self, text: str, top_k: int) -> list[Hit]:
        if top_k < 1:
            raise ValueError("top_k must be >= 1")
        count = self._collection.count()
        if count == 0:
            return []
        result = self._collection.query(
            query_embeddings=cast(Any, [self._embedder.embed_query(text)]),
            n_results=min(top_k, count),
            include=["documents", "metadatas", "distances"],
        )
        ids = result["ids"][0]
        documents = (result.get("documents") or [[]])[0]
        metadatas = (result.get("metadatas") or [[]])[0]
        distances = (result.get("distances") or [[]])[0]
        hits: list[Hit] = []
        for chunk_id, document, metadata, distance in zip(
            ids,
            documents,
            metadatas,
            distances,
            strict=True,
        ):
            meta = metadata or {}
            hits.append(
                Hit(
                    chunk_id=chunk_id,
                    paper_id=str(meta.get("paper_id", "")),
                    title=str(meta.get("title", "")),
                    authors=_decode_authors(meta.get("authors_json")),
                    chunk_index=_as_int(meta.get("chunk_index")),
                    start_index=_as_int(meta.get("start_index")),
                    score=1.0 - _as_float(distance),
                    text=document or "",
                    parser_version=str(meta.get("parser_version", "v0")),
                )
            )
        return hits

    def list_papers(self) -> list[PaperSummary]:
        result = self._collection.get(include=["metadatas"])
        papers: dict[str, _PaperAccumulator] = {}
        for metadata in result.get("metadatas") or []:
            meta = metadata or {}
            paper_id = str(meta.get("paper_id", ""))
            if not paper_id:
                continue
            current = papers.setdefault(
                paper_id,
                {
                    "title": str(meta.get("title", "")),
                    "authors": _decode_authors(meta.get("authors_json")),
                    "chunks": 0,
                },
            )
            current["chunks"] += 1
        return [
            PaperSummary(
                paper_id=paper_id,
                title=str(values["title"]),
                authors=values["authors"],
                chunks=values["chunks"],
            )
            for paper_id, values in sorted(papers.items())
        ]

    def get_paper_text(self, paper_id: str) -> str:
        result = self._collection.get(
            where={"paper_id": paper_id},
            include=["documents", "metadatas"],
        )
        documents = result.get("documents") or []
        metadatas = result.get("metadatas") or []
        if not documents:
            raise KeyError(f"paper not found: {paper_id}")
        ordered = sorted(
            zip(documents, metadatas, strict=True),
            key=lambda item: _as_int((item[1] or {}).get("chunk_index")),
        )
        return "\n\n".join(document or "" for document, _ in ordered)
