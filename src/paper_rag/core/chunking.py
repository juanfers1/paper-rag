"""Deterministic recursive text chunking (ADR-007)."""

from langchain_text_splitters import RecursiveCharacterTextSplitter

from paper_rag.config import ChunkingConfig
from paper_rag.core.models import Chunk, Paper


def chunk_paper(paper: Paper, cfg: ChunkingConfig) -> list[Chunk]:
    splitter = RecursiveCharacterTextSplitter(
        chunk_size=cfg.size,
        chunk_overlap=cfg.overlap,
        length_function=len,
        add_start_index=True,
    )
    documents = splitter.create_documents([paper.text])
    return [
        Chunk(
            id=f"{paper.id}:{index:04d}",
            paper_id=paper.id,
            title=paper.title,
            authors=paper.authors,
            text=document.page_content,
            chunk_index=index,
            start_index=int(document.metadata.get("start_index", 0)),
            source_path=paper.source_path,
            content_hash=paper.content_hash,
        )
        for index, document in enumerate(documents)
    ]
