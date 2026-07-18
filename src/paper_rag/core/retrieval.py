from paper_rag.core.models import Hit
from paper_rag.core.vectorstore import VectorStore


def retrieve(store: VectorStore, question: str, top_k: int) -> list[Hit]:
    if not question.strip():
        raise ValueError("question must not be empty")
    return store.query(question, top_k)
