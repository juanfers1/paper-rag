"""Domain models for the minimal local RAG pipeline."""

from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from paper_rag.config import PARSER_VERSION


class Paper(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    title: str
    authors: list[str] = Field(default_factory=list)
    text: str
    source_path: Path
    content_hash: str
    page_count: int = Field(ge=1)


class Chunk(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    paper_id: str
    title: str
    authors: list[str] = Field(default_factory=list)
    text: str
    chunk_index: int = Field(ge=0)
    start_index: int = Field(ge=0)
    source_path: Path
    content_hash: str
    parser_version: str = PARSER_VERSION


class AddReport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    requested: int
    added: int
    existing: int
    added_ids: list[str] = Field(default_factory=list)


class Hit(BaseModel):
    model_config = ConfigDict(extra="forbid")

    chunk_id: str
    paper_id: str
    title: str
    authors: list[str] = Field(default_factory=list)
    chunk_index: int
    score: float
    text: str
    start_index: int = 0
    parser_version: str = PARSER_VERSION


class PaperSummary(BaseModel):
    model_config = ConfigDict(extra="forbid")

    paper_id: str
    title: str
    authors: list[str] = Field(default_factory=list)
    chunks: int = Field(ge=1)


class SourceRef(BaseModel):
    model_config = ConfigDict(extra="forbid")

    paper_id: str
    title: str
    authors: list[str] = Field(default_factory=list)
    chunk_ids: list[str] = Field(default_factory=list)


class Answer(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str
    sources: list[SourceRef]
    record_id: int
    requested_model_id: str
    effective_model_id: str


class AbstentionAnswer(BaseModel):
    """Fusion-mode response when the experimental gate rejects grounding."""

    model_config = ConfigDict(extra="forbid")

    text: str
    sources: list[SourceRef] = Field(default_factory=list)
    job_id: str
    abstained: Literal[True] = True
    gate_decision: dict[str, object]
