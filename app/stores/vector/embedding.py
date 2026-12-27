"""Deterministic local embedding. An empty remote configuration uses this."""

from __future__ import annotations

import hashlib
import json
import math
import re
from typing import TYPE_CHECKING, Protocol, get_args
from urllib.request import Request
from time import monotonic, sleep
from random import uniform

import httpx

from app.domain.models import AttendanceStatus
from app.domain.concepts import FIELD_PATTERNS, STATUS_PATTERNS
from app.retrieval.packing import approved_clock
from app.retrieval import telemetry
from app.domain.json_response import decode_provider_json
from threading import BoundedSemaphore, Lock

from app.generation.providers import is_local_ollama_model, local_ollama_endpoint, local_ollama_opener

TOKEN = re.compile(r"[a-z0-9]+")
if TYPE_CHECKING:
    from app.stores.metadata.store import StoredChunk


class EmbeddingFailure(ValueError):
    """Sanitized failure safe for the index boundary."""


OPENROUTER_MODEL = "qwen/qwen3-embedding-8b"
OPENROUTER_DIMENSION = 4096
_QUERY_CONCEPTS = {
    "work from home remote working telecommuting": STATUS_PATTERNS["work_from_home"],
    **{status: STATUS_PATTERNS[status] for status in ("present", "absent", "leave", "holiday")},
    "check in arrival": FIELD_PATTERNS["check_in"], "check out departure": FIELD_PATTERNS["check_out"],
    "total hours worked": FIELD_PATTERNS["total_hours"], "department": re.compile(r"\bdepartments?\b", re.I),
    "attendance status": re.compile(r"\bstatus\b", re.I), "source evidence": re.compile(r"\b(?:source|evidence|citation|record)\w*\b", re.I),
}


def document_projection(chunk: StoredChunk) -> str:
    if chunk.review_status != "accepted" or chunk.document_status != "active":
        raise EmbeddingFailure("embedding ineligible document")
    fields = []
    if chunk.attendance_status in get_args(AttendanceStatus):
        fields.append("attendance status " + chunk.attendance_status.replace("_", " "))
    for label, value in (("check in arrival", chunk.check_in), ("check out departure", chunk.check_out)):
        if approved_clock(value):
            fields.append(f"{label} {value}")
    hours = chunk.total_hours
    if type(hours) in {int, float} and math.isfinite(hours) and 0 <= hours <= 24:
        fields.append(f"total hours worked {hours}")
    if not fields:
        raise EmbeddingFailure("embedding empty document projection")
    return "\n".join(fields)


def query_projection(question: str) -> str:
    if not question.strip() or len(question.encode("utf-8")) > 4096:
        raise EmbeddingFailure("embedding invalid query input")
    # Only fixed vocabulary leaves the service. Names, IDs, raw instructions,
    # dates, department labels and other free text remain in local filtering.
    concepts = [label for label, pattern in _QUERY_CONCEPTS.items() if pattern.search(question)]
    return "attendance evidence " + " ".join(concepts)


class OpenRouterEmbedder:
    dimension = OPENROUTER_DIMENSION
    model = OPENROUTER_MODEL
    projection_version = "attendance-fields-v1"
    upstream = "deepinfra"
    instruction = "Given an attendance evidence query, retrieve relevant accepted attendance records."
    identity = hashlib.sha256(f"openrouter:{model}:{dimension}:cosine:{upstream}:{projection_version}".encode()).hexdigest()
    query_projection_version = "query-v2"
    cache_version = hashlib.sha256(f"{identity}:{instruction}:{query_projection_version}".encode()).hexdigest()
    collection = f"attendance_semantic_{identity}"

    def __init__(self, api_key: str, model: str, dimension: int, timeout: float) -> None:
        if model != self.model or dimension != self.dimension or not 0 < timeout <= 60:
            raise ValueError("Invalid OpenRouter embedding configuration.")
        if not api_key or any(not 33 <= ord(char) <= 126 for char in api_key):
            raise ValueError("OPENROUTER_API_KEY is missing or invalid.")
        self._key = api_key
        self.timeout = timeout
        self.calls = 0
        self.input_tokens = 0
        self._slots = BoundedSemaphore(2)
        self._lock = Lock()
        self._retry_at = 0.0

    def embed_document(self, chunk: StoredChunk) -> list[float]:
        return self._request(document_projection(chunk))

    def embed(self, text: str) -> list[float]:
        return self._request(f"Instruct: {self.instruction}\nQuery: {query_projection(text)}")

    def _request(self, text: str) -> list[float]:
        with self._lock:
            if monotonic() < self._retry_at:
                raise EmbeddingFailure("embedding rate limited")
            if not self._slots.acquire(blocking=False):
                raise EmbeddingFailure("embedding provider busy")
        try:
            return self._request_locked(text)
        finally:
            self._slots.release()

    def _request_locked(self, text: str) -> list[float]:
        if not text.strip() or len(text.encode("utf-8")) > 8192:
            raise EmbeddingFailure("embedding invalid input")
        deadline = monotonic() + telemetry.remaining(self.timeout)
        for attempt in range(2):
            with self._lock:
                if monotonic() < self._retry_at:
                    raise EmbeddingFailure("embedding rate limited")
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise EmbeddingFailure("embedding timeout")
            delay = uniform(0.1, 0.3)
            try:
                with httpx.Client(timeout=remaining, trust_env=False, follow_redirects=False) as client:
                    self.calls += 1
                    telemetry.count("embedding_http_attempts")
                    with client.stream("POST", "https://openrouter.ai/api/v1/embeddings", headers={"Authorization": f"Bearer {self._key}"}, json={
                        "model": self.model, "input": text, "dimensions": self.dimension, "encoding_format": "float",
                        "provider": {"only": [self.upstream], "allow_fallbacks": False, "data_collection": "deny"},
                    }) as response:
                        status = response.status_code
                        if status == 200:
                            body = bytearray()
                            for block in response.iter_bytes(chunk_size=4096):
                                if monotonic() >= deadline:
                                    raise EmbeddingFailure("embedding timeout")
                                body.extend(block)
                                if len(body) > 262144:
                                    raise EmbeddingFailure("embedding invalid response")
                            if monotonic() >= deadline:
                                raise EmbeddingFailure("embedding timeout")
                            return self._parse(body)
                        reason = {400: "embedding invalid request", 401: "embedding authentication failed", 403: "embedding access denied", 402: "embedding credits exhausted", 404: "embedding model unavailable", 429: "embedding rate limited", 408: "embedding timeout"}.get(status, "embedding upstream unavailable" if status >= 500 else "embedding invalid response")
                        if status == 429:
                            retry_header = response.headers.get("Retry-After", "")
                            wait = int(retry_header) if retry_header.isdecimal() and len(retry_header) <= 6 else 15
                            with self._lock:
                                self._retry_at = max(self._retry_at, monotonic() + wait)
                            raise EmbeddingFailure(reason)
                        if status not in {408, 500, 502, 503, 504, 529}:
                            raise EmbeddingFailure(reason)
                        retry_after = response.headers.get("Retry-After", "")
                        if retry_after.isdecimal() and len(retry_after) <= 6:
                            delay = max(delay, int(retry_after))
                        elif retry_after:
                            raise EmbeddingFailure(reason)
            except httpx.TimeoutException:
                reason = "embedding timeout"
            except httpx.TransportError:
                reason = "embedding upstream unavailable"
            if attempt or monotonic() + delay >= deadline:
                raise EmbeddingFailure(reason) from None
            sleep(delay)
        raise EmbeddingFailure("embedding upstream unavailable")

    def _parse(self, body: bytes) -> list[float]:
        try:
            payload = decode_provider_json(body)
            if not isinstance(payload, dict) or payload.get("error"):
                raise ValueError
            if "model" in payload and (not isinstance(payload["model"], str) or payload["model"].casefold() != self.model):
                raise ValueError
            if "provider" in payload and (not isinstance(payload["provider"], str) or payload["provider"].casefold() != self.upstream):
                raise ValueError
            data = payload["data"]
            if not isinstance(data, list) or len(data) != 1 or type(data[0]["index"]) is not int or data[0]["index"] != 0:
                raise ValueError
            vector = data[0]["embedding"]
            if (
                not isinstance(vector, list) or len(vector) != self.dimension
                or not all(type(v) in {int, float} and math.isfinite(v) and abs(v) <= 3.402823466e38 for v in vector)
                or not any(abs(v) >= 2 ** -149 for v in vector)
            ):
                raise ValueError
            usage = payload.get("usage")
            telemetry.token_usage("embedding", usage)
            tokens = usage.get("prompt_tokens") if isinstance(usage, dict) else None
            if type(tokens) is int and 0 <= tokens <= 10_000_000:
                self.input_tokens += tokens
            return vector
        except (ValueError, TypeError, KeyError, IndexError, AttributeError, OverflowError, RecursionError):
            raise EmbeddingFailure("embedding invalid response") from None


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
        timeout = telemetry.remaining(self.timeout)
        if timeout <= 0:
            raise EmbeddingFailure("embedding timeout")
        with self.opener.open(request, timeout=timeout) as response:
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
