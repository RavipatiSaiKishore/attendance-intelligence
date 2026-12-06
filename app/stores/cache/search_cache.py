"""Cache keyword and vector searches by scope. The value is chunk ids, not another tenant's text."""

from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Callable, Collection
from dataclasses import dataclass
from threading import Lock

from app.domain.models import RequestContext
from app.stores.keyword.search import search_exact
from app.stores.metadata.store import MetadataStore, StoredChunk
from app.stores.vector.index import PAYLOAD_VERSION, SEARCH_LIMIT, VectorIndex

CACHE_TTL_SECONDS = 60
KEYWORD_MODE = "keyword"
VECTOR_MODE = "vector"


def cached_keyword_search(
    cache: SearchCache,
    store: MetadataStore,
    context: RequestContext,
    allowed_entities: Collection[str],
    term: str,
    *,
    window: tuple[str, str] | None = None,
    employee_ids: tuple[str, ...] = (),
    limit: int | None = None,
    revision: str | None = None,
) -> list[StoredChunk]:
    return _cached(
        cache, store, context, allowed_entities, KEYWORD_MODE, term,
        lambda stripped: search_exact(
            store, context, allowed_entities, stripped,
            window=window, employee_ids=employee_ids, limit=limit,
        ),
        window=window, employee_ids=employee_ids, limit=limit, revision=revision,
    )


def cached_vector_search(
    cache: SearchCache,
    index: VectorIndex,
    store: MetadataStore,
    context: RequestContext,
    allowed_entities: Collection[str],
    question: str,
    *,
    window: tuple[str, str] | None = None,
    employee_ids: tuple[str, ...] = (),
    revision: str | None = None,
) -> list[StoredChunk]:
    embedder = index.embedder
    embedding = (
        type(embedder).__module__, type(embedder).__qualname__, embedder.dimension,
        getattr(embedder, "cache_version", None),
    )
    return _cached(
        cache, store, context, allowed_entities, VECTOR_MODE, question,
        lambda stripped: index.search_similar(
            store, context, allowed_entities, stripped, window=window, employee_ids=employee_ids,
        ),
        window=window, employee_ids=employee_ids, limit=SEARCH_LIMIT,
        revision=revision, embedding=embedding,
    )


def _cached(
    cache: SearchCache,
    store: MetadataStore,
    context: RequestContext,
    allowed_entities: Collection[str],
    mode: str,
    term: str,
    search: Callable[[str], list[StoredChunk]],
    *,
    window: tuple[str, str] | None,
    employee_ids: tuple[str, ...],
    limit: int | None,
    revision: str | None,
    embedding: tuple | None = None,
) -> list[StoredChunk]:
    stripped = term.strip()
    if not stripped or not allowed_entities:
        return []
    if revision is None:
        revision = store.corpus_revision(context, allowed_entities)
    key = cache_key(
        context, allowed_entities, mode, stripped, window=window, employee_ids=employee_ids,
        limit=limit, revision=revision, embedding=embedding,
    )
    cached_ids = cache.get(key)
    if cached_ids is not None and (limit is None or len(cached_ids) <= limit):
        visible = store.scoped_chunks_by_ids(
            context, allowed_entities, cached_ids, window=window, employee_ids=employee_ids,
        )
        if mode == KEYWORD_MODE:
            visible = [
                chunk for chunk in visible
                if chunk.employee_id == stripped or (chunk.employee_name or "").lower() == stripped.lower()
            ]
        if [chunk.id for chunk in visible] == cached_ids:
            return visible
    found = search(stripped)
    # Index writes follow SQL commits, so an empty vector result is not definitive.
    if found or mode == KEYWORD_MODE:
        cache.set(key, [chunk.id for chunk in found])
    return found


def cache_key(
    context: RequestContext,
    allowed_entities: Collection[str],
    mode: str,
    term: str,
    *,
    window: tuple[str, str] | None = None,
    employee_ids: tuple[str, ...] = (),
    limit: int | None = None,
    revision: str | None = None,
    embedding: tuple | None = None,
) -> str:
    payload = {
        "version": 3,
        "index_format": PAYLOAD_VERSION,
        "product_id": context.product_id,
        "tenant_id": context.tenant_id,
        "module": context.module,
        "role": context.role,
        "classification": context.classification,
        "entities": sorted({entity.strip() for entity in allowed_entities if entity.strip()}),
        "mode": mode,
        "window": window,
        "employee_ids": sorted(set(employee_ids)),
        "limit": limit,
        "revision": revision,
        "embedding": embedding,
        "term_digest": hashlib.sha256(normalize_term(mode, term).encode()).hexdigest(),
    }
    encoded = json.dumps(payload, separators=(",", ":"), sort_keys=True).encode()
    return "attendance-search:v3:" + hashlib.sha256(encoded).hexdigest()


def normalize_term(mode: str, term: str) -> str:
    """Names share case and surrounding space. An employee id keeps its case."""

    stripped = term.strip()
    if mode == KEYWORD_MODE and _is_employee_id(stripped):
        return stripped
    if mode == KEYWORD_MODE:
        # A database collation can handle non-ASCII casing differently from Python.
        return stripped.lower() if stripped.isascii() else stripped
    return stripped


def _is_employee_id(term: str) -> bool:
    return bool(term) and " " not in term and any(character.isdigit() for character in term)


class SearchCache:
    def health_status(self) -> str:
        return "not_configured"

    def get(self, key: str) -> list[str] | None:
        raise NotImplementedError

    def set(self, key: str, chunk_ids: list[str]) -> None:
        raise NotImplementedError


@dataclass
class _MemoryEntry:
    chunk_ids: list[str]
    expires_at: float


class MemorySearchCache(SearchCache):
    def health_status(self) -> str:
        return "in_memory"

    def __init__(
        self,
        *,
        ttl_seconds: float = CACHE_TTL_SECONDS,
        max_entries: int = 256,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.ttl_seconds = ttl_seconds
        self.max_entries = max_entries
        self.clock = clock
        self._entries: dict[str, _MemoryEntry] = {}
        self._lock = Lock()

    def get(self, key: str) -> list[str] | None:
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return None
            if entry.expires_at <= self.clock():
                del self._entries[key]
                return None
            return list(entry.chunk_ids)

    def set(self, key: str, chunk_ids: list[str]) -> None:
        with self._lock:
            now = self.clock()
            expired = [stored for stored, entry in self._entries.items() if entry.expires_at <= now]
            for stored in expired:
                del self._entries[stored]
            if key not in self._entries and len(self._entries) >= self.max_entries:
                return
            self._entries[key] = _MemoryEntry(list(chunk_ids), now + self.ttl_seconds)


class RedisSearchCache(SearchCache):
    """Redis is optional. A connection error is a miss, and a failed write is ignored."""

    def __init__(self, client: object, *, ttl_seconds: int = CACHE_TTL_SECONDS) -> None:
        self.client = client
        self.ttl_seconds = ttl_seconds

    def health_status(self) -> str:
        try:
            return "up" if self.client.ping() else "unavailable"  # type: ignore[attr-defined]
        except Exception:
            return "unavailable"

    def get(self, key: str) -> list[str] | None:
        try:
            raw = self.client.get(key)  # type: ignore[attr-defined]
        except Exception:
            return None
        if raw is None:
            return None
        try:
            loaded = json.loads(raw)
        except (UnicodeDecodeError, ValueError, TypeError):
            return None
        if not isinstance(loaded, list) or not all(isinstance(item, str) for item in loaded):
            return None
        return loaded

    def set(self, key: str, chunk_ids: list[str]) -> None:
        try:
            self.client.set(key, json.dumps(chunk_ids), ex=self.ttl_seconds)  # type: ignore[attr-defined]
        except Exception:
            return


def build_search_cache(redis_url: str = "", *, timeout_seconds: float = 2) -> SearchCache:
    if not redis_url.strip():
        return MemorySearchCache()
    import redis
    from redis.backoff import NoBackoff
    from redis.retry import Retry

    client = redis.Redis.from_url(
        redis_url.strip(), socket_connect_timeout=timeout_seconds, socket_timeout=timeout_seconds,
        retry=Retry(NoBackoff(), 0),
    )
    return RedisSearchCache(client)
