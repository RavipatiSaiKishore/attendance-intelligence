"""Deterministic local embedding. An empty remote configuration uses this."""

from __future__ import annotations

import hashlib
import json
import math
import re
from typing import Protocol
from urllib.request import Request

from app.generation.providers import is_local_ollama_model, local_ollama_endpoint, local_ollama_opener

TOKEN = re.compile(r"[a-z0-9]+")


class Embedder(Protocol):
    dimension: int

    def embed(self, text: str) -> list[float]:
        """Return one vector of `dimension` floats."""


class LocalEmbedder:
    """Hash tokens into a fixed vector. The same text always yields the same vector."""

    dimension = 32
    cache_version = 1

    def embed(self, text: str) -> list[float]:
        vector = [0.0] * self.dimension
        for token in TOKEN.findall(text.lower()):
            digest = hashlib.sha256(token.encode("utf-8")).digest()
            bucket = digest[0] % self.dimension
            sign = 1.0 if digest[1] % 2 == 0 else -1.0
            vector[bucket] += sign
        norm = math.sqrt(sum(value * value for value in vector))
        if norm == 0:
            return vector
        return [value / norm for value in vector]


class OllamaEmbedder:
    """Generate semantic embeddings with a locally served model."""

    def __init__(self, origin: str, model: str, dimension: int, timeout: float) -> None:
        self.endpoint = local_ollama_endpoint(origin, "/api/embed")
        if not is_local_ollama_model(model):
            raise ValueError("RETRIEVAL_EMBEDDING_MODEL must be a valid local model name.")
        self.model = model
        self.dimension = dimension
        self.timeout = timeout
        self.cache_version = hashlib.sha256(f"ollama-v1:{model}:{dimension}".encode()).hexdigest()
        self.collection = f"attendance_semantic_{self.cache_version}"
        self.opener = local_ollama_opener()

    def embed(self, text: str) -> list[float]:
        body = json.dumps({"model": self.model, "input": text, "truncate": False}).encode()
        request = Request(self.endpoint, data=body, headers={"Content-Type": "application/json"})
        with self.opener.open(request, timeout=self.timeout) as response:
            raw = response.read(262145)
        if len(raw) > 262144:
            raise ValueError("Embedding response exceeds the size limit.")
        vectors = json.loads(raw)["embeddings"]
        if not isinstance(vectors, list) or len(vectors) != 1:
            raise ValueError("Expected one embedding.")
        vector = vectors[0]
        if (
            not isinstance(vector, list) or len(vector) != self.dimension
            or not all(type(value) in {float, int} and math.isfinite(value) for value in vector)
            or not any(vector)
        ):
            raise ValueError("Embedding is invalid or has an unexpected dimension.")
        return vector
