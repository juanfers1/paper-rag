"""Real local embeddings plus a deterministic, network-free test implementation."""

from __future__ import annotations

import hashlib
import math
import re
from typing import Protocol

_TOKENS = re.compile(r"\w+", re.UNICODE)
_MODEL_ALIASES = {"bge-small-en-v1.5": "BAAI/bge-small-en-v1.5"}


class Embedder(Protocol):
    def embed_documents(self, texts: list[str]) -> list[list[float]]: ...

    def embed_query(self, text: str) -> list[float]: ...


class DeterministicHashEmbedder:
    """Sparse feature hashing for reproducible tests without model downloads."""

    def __init__(self, dimensions: int = 256):
        if dimensions < 8:
            raise ValueError("dimensions must be >= 8")
        self.dimensions = dimensions

    def _embed(self, text: str) -> list[float]:
        tokens = [token.casefold() for token in _TOKENS.findall(text)]
        features = tokens + [f"{a}::{b}" for a, b in zip(tokens, tokens[1:], strict=False)]
        vector = [0.0] * self.dimensions
        for feature in features:
            digest = hashlib.sha256(feature.encode("utf-8")).digest()
            index = int.from_bytes(digest[:8], "big") % self.dimensions
            vector[index] += 1.0
        norm = math.sqrt(sum(value * value for value in vector))
        if norm:
            vector = [value / norm for value in vector]
        return vector

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        return [self._embed(text) for text in texts]

    def embed_query(self, text: str) -> list[float]:
        return self._embed(text)


class SentenceTransformerEmbedder:
    """Lazy sentence-transformers wrapper; indexing remains local and API-free."""

    def __init__(self, model_name: str = "bge-small-en-v1.5"):
        self.model_name = _MODEL_ALIASES.get(model_name, model_name)
        self._model = None

    def _get_model(self):  # type: ignore[no-untyped-def]
        if self._model is None:
            from sentence_transformers import SentenceTransformer

            self._model = SentenceTransformer(self.model_name)
        return self._model

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        embeddings = self._get_model().encode(texts, normalize_embeddings=True)
        return [list(map(float, embedding)) for embedding in embeddings]

    def embed_query(self, text: str) -> list[float]:
        return self.embed_documents([text])[0]
