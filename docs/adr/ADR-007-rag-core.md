# ADR-007 — RAG core

Status: accepted (PR-0)

Per Appendix A: `pypdf` for extraction, `langchain-text-splitters` `RecursiveCharacterTextSplitter` (size/overlap from config), `sentence-transformers` with `bge-small-en-v1.5` default (local, no API cost to index), Chroma `PersistentClient` at `data/chroma_db/`. Deterministic IDs: `paper_id = sha256(file_bytes)[:16]`, `chunk_id = f"{paper_id}:{chunk_index:04d}"`. `add_chunks` is idempotent by chunk_id and reports added vs. already-present. `ask` = retrieve top-k → generate **through the policy engine and provider layer** with source citations (title/authors per paper used). Never instantiate a provider SDK client outside `providers/`.
