"""The search cache stores chunk ids and reads them back through the caller's scope."""

from pathlib import Path

import pytest
from qdrant_client import QdrantClient

from app.domain.models import RequestContext
from app.ingestion.ingest import ingest_file
from app.stores.cache.search_cache import (
    MemorySearchCache,
    RedisSearchCache,
    cache_key,
    cached_keyword_search,
    cached_vector_search,
)
from app.stores.keyword.search import search_exact
from app.stores.metadata.store import MetadataStore
from app.stores.vector.index import IndexFailure, VectorIndex

ROOT = Path(__file__).resolve().parents[2]
ENGINEERING = ROOT / "sample_data" / "csv" / "tenant_a_engineering_week.csv"
SALES = ROOT / "sample_data" / "csv" / "tenant_b_sales_week.csv"
TENANT_A_ENTITIES = frozenset({"ENT-ENG", "ENT-FIN", "ENT-HR", "ENT-FAC", "ENT-REC"})
TENANT_B_ENTITIES = frozenset({"ENT-SALES"})
RAW_KEY = "cache-test-raw-api-key"


def context(**overrides: str) -> RequestContext:
    values = {
        "product_id": "attendance_intelligence",
        "tenant_id": "tenant_a",
        "entity_id": "ENT-ENG",
        "module": "attendance",
        "role": "hr_admin",
        "classification": "internal",
    }
    values.update(overrides)
    return RequestContext(**values)


def test_second_tenant_a_search_does_not_repeat_and_tenant_b_still_searches(monkeypatch) -> None:
    store = _loaded_store()
    cache = MemorySearchCache()
    tenant_a = context()
    tenant_b = context(tenant_id="tenant_b", entity_id="ENT-SALES")
    keyword_calls = _count_calls(monkeypatch, "app.stores.cache.search_cache.search_exact", search_exact)
    index = VectorIndex(QdrantClient(location=":memory:"))
    for caller, path in ((tenant_a, ENGINEERING), (tenant_b, SALES)):
        result = ingest_file(store, path, caller, root=ROOT)
        index.index_document(store, caller, result.document_id, [])
    vector_calls = _count_method(index, "search_similar")

    first = cached_keyword_search(cache, store, tenant_a, TENANT_A_ENTITIES, "E002")
    second = cached_keyword_search(cache, store, tenant_a, TENANT_A_ENTITIES, "E002")
    other = cached_keyword_search(cache, store, tenant_b, TENANT_B_ENTITIES, "E002")
    vector_first = cached_vector_search(cache, index, store, tenant_a, TENANT_A_ENTITIES, "Arun Mehta E002")
    vector_second = cached_vector_search(cache, index, store, tenant_a, TENANT_A_ENTITIES, "Arun Mehta E002")
    vector_other = cached_vector_search(cache, index, store, tenant_b, TENANT_B_ENTITIES, "Arun Mehta E002")

    assert first and {chunk.employee_id for chunk in first} == {"E002"}
    assert [chunk.id for chunk in second] == [chunk.id for chunk in first]
    assert other == []
    assert keyword_calls["n"] == 2
    assert vector_first[0].employee_id == "E002"
    assert [chunk.id for chunk in vector_second] == [chunk.id for chunk in vector_first]
    assert all(chunk.tenant_id == "tenant_b" for chunk in vector_other)
    assert vector_calls["n"] == 2
    stored = json_dump(cache)
    assert RAW_KEY not in stored
    assert "api_key" not in stored


def test_name_case_and_spaces_share_an_entry_and_ids_keep_case(monkeypatch) -> None:
    store = _loaded_store()
    cache = MemorySearchCache()
    tenant_a = context()
    calls = _count_calls(monkeypatch, "app.stores.cache.search_cache.search_exact", search_exact)

    cached_keyword_search(cache, store, tenant_a, TENANT_A_ENTITIES, "Arun Mehta")
    cached_keyword_search(cache, store, tenant_a, TENANT_A_ENTITIES, "  arun mehta  ")
    cached_keyword_search(cache, store, tenant_a, TENANT_A_ENTITIES, "E002")
    cached_keyword_search(cache, store, tenant_a, TENANT_A_ENTITIES, " E002 ")
    cached_keyword_search(cache, store, tenant_a, TENANT_A_ENTITIES, "e002")

    assert calls["n"] == 3


def test_empty_match_is_cached_and_a_failure_is_not(monkeypatch) -> None:
    store = _loaded_store()
    cache = MemorySearchCache()
    tenant_a = context()
    calls = _count_calls(monkeypatch, "app.stores.cache.search_cache.search_exact", search_exact)

    assert cached_keyword_search(cache, store, tenant_a, TENANT_A_ENTITIES, "NOBODY") == []
    assert cached_keyword_search(cache, store, tenant_a, TENANT_A_ENTITIES, "NOBODY") == []
    assert calls["n"] == 1

    index = VectorIndex(QdrantClient(location=":memory:"))

    def explode(*_args, **_kwargs):
        raise IndexFailure("vector store unavailable")

    index.search_similar = explode  # type: ignore[method-assign]
    with pytest.raises(IndexFailure):
        cached_vector_search(cache, index, store, tenant_a, TENANT_A_ENTITIES, "Arun Mehta")
    key = cache_key(tenant_a, TENANT_A_ENTITIES, "vector", "Arun Mehta")
    assert cache.get(key) is None


def test_superseded_ids_are_dropped_and_the_search_runs_again(monkeypatch, tmp_path: Path) -> None:
    store = MetadataStore()
    cache = MemorySearchCache()
    tenant_a = context()
    copy = tmp_path / "engineering.csv"
    original = ENGINEERING.read_text(encoding="utf-8")
    copy.write_text(original, encoding="utf-8")
    ingest_file(store, copy, tenant_a, root=copy.parent)
    calls = _count_calls(monkeypatch, "app.stores.cache.search_cache.search_exact", search_exact)
    first = cached_keyword_search(cache, store, tenant_a, TENANT_A_ENTITIES, "E002")
    copy.write_text(
        original.replace(
            "2026-03-10,E002,Arun Mehta,Engineering,Absent,,,0",
            "2026-03-10,E002,Arun Mehta,Engineering,Present,09:00,18:00,9",
        ),
        encoding="utf-8",
    )
    replaced = ingest_file(store, copy, tenant_a, root=copy.parent)
    second = cached_keyword_search(cache, store, tenant_a, TENANT_A_ENTITIES, "E002")

    assert calls["n"] == 2
    assert first and second
    assert {chunk.document_id for chunk in second} == {replaced.document_id}
    assert {chunk.document_id for chunk in first}.isdisjoint({chunk.document_id for chunk in second})


def test_a_full_cache_or_a_failed_write_still_returns_the_search(monkeypatch) -> None:
    store = _loaded_store()
    cache = MemorySearchCache(max_entries=1)
    tenant_a = context()
    calls = _count_calls(monkeypatch, "app.stores.cache.search_cache.search_exact", search_exact)

    found = cached_keyword_search(cache, store, tenant_a, TENANT_A_ENTITIES, "E002")
    missed = cached_keyword_search(cache, store, tenant_a, TENANT_A_ENTITIES, "E101")
    again = cached_keyword_search(cache, store, tenant_a, TENANT_A_ENTITIES, "E002")
    missed_again = cached_keyword_search(cache, store, tenant_a, TENANT_A_ENTITIES, "E101")

    assert found and again
    assert [chunk.id for chunk in again] == [chunk.id for chunk in found]
    assert missed == []
    assert missed_again == []
    assert calls["n"] == 3

    class DownRedis:
        def get(self, _key: str) -> None:
            raise ConnectionError("redis down")

        def set(self, _key: str, _value: str, ex: int | None = None) -> None:
            raise ConnectionError("redis down")

    redis_cache = RedisSearchCache(DownRedis())
    assert cached_keyword_search(redis_cache, store, tenant_a, TENANT_A_ENTITIES, "E002")


def test_an_expired_entry_does_not_block_the_cache_and_searches_again(monkeypatch) -> None:
    store = _loaded_store()
    now = {"t": 0.0}
    cache = MemorySearchCache(ttl_seconds=60, clock=lambda: now["t"])
    tenant_a = context()
    calls = _count_calls(monkeypatch, "app.stores.cache.search_cache.search_exact", search_exact)

    cached_keyword_search(cache, store, tenant_a, TENANT_A_ENTITIES, "E002")
    now["t"] = 61
    cached_keyword_search(cache, store, tenant_a, TENANT_A_ENTITIES, "E002")

    assert calls["n"] == 2
    full = MemorySearchCache(max_entries=1, ttl_seconds=60, clock=lambda: now["t"])
    full.set("first", ["kept"])
    now["t"] = 200
    full.set("second", ["fresh"])
    assert full.get("second") == ["fresh"]


def test_a_missing_vector_index_is_not_cached_as_an_empty_match(monkeypatch) -> None:
    store = _loaded_store()
    index = VectorIndex(QdrantClient(location=":memory:"))
    cache = MemorySearchCache()
    tenant_a = context()
    calls = _count_method(index, "search_similar")

    assert cached_vector_search(cache, index, store, tenant_a, TENANT_A_ENTITIES, "Arun Mehta E002") == []
    result = ingest_file(store, ENGINEERING, tenant_a, root=ROOT)
    index.index_document(store, tenant_a, result.document_id, [])
    found = cached_vector_search(cache, index, store, tenant_a, TENANT_A_ENTITIES, "Arun Mehta E002")

    assert calls["n"] == 2
    assert found and found[0].employee_id == "E002"


def _loaded_store() -> MetadataStore:
    store = MetadataStore()
    ingest_file(store, ENGINEERING, context(), root=ROOT)
    ingest_file(store, SALES, context(tenant_id="tenant_b", entity_id="ENT-SALES"), root=ROOT)
    return store


def _count_calls(monkeypatch, target: str, original) -> dict[str, int]:
    calls = {"n": 0}

    def wrapped(*args, **kwargs):
        calls["n"] += 1
        return original(*args, **kwargs)

    monkeypatch.setattr(target, wrapped)
    return calls


def _count_method(owner: object, name: str) -> dict[str, int]:
    calls = {"n": 0}
    original = getattr(owner, name)

    def wrapped(*args, **kwargs):
        calls["n"] += 1
        return original(*args, **kwargs)

    setattr(owner, name, wrapped)
    return calls


def json_dump(cache: MemorySearchCache) -> str:
    return str(cache._entries)


def test_legacy_repair_invalidates_cached_ranking(monkeypatch):
    store = _loaded_store()
    caller = context()
    index = VectorIndex(QdrantClient(location=":memory:"))
    cache = MemorySearchCache()
    result = ingest_file(store, ENGINEERING, caller, root=ROOT)
    index.index_document(store, caller, result.document_id, [])
    calls = _count_method(index, "search_similar")
    first = cached_vector_search(cache, index, store, caller, TENANT_A_ENTITIES, "Arun Mehta")
    assert first
    assert cached_vector_search(cache, index, store, caller, TENANT_A_ENTITIES, "Arun Mehta") == first
    index.client.delete(collection_name=index.collection, points_selector=[first[0].id])
    index.retry_document(store, caller, result.document_id)
    assert cached_vector_search(cache, index, store, caller, TENANT_A_ENTITIES, "Arun Mehta")
    assert calls["n"] == 2


@pytest.mark.parametrize("payload", [b'[' + b'[' * 2000, b'["duplicate", "duplicate"]', b'x' * 32769])
def test_malformed_redis_cache_entry_is_a_safe_miss(payload):
    class RedisStub:
        def get(self, key):
            return payload
    assert RedisSearchCache(RedisStub()).get("hashed-key") is None


def test_repeated_provider_failure_is_skipped_only_within_same_request(monkeypatch):
    from app.retrieval.telemetry import query_trace
    from app.stores.vector.index import IndexFailure

    store = _loaded_store()
    caller = context()
    index = VectorIndex(QdrantClient(location=":memory:"))
    index.backfill_scope(store, caller, TENANT_A_ENTITIES)
    cache = MemorySearchCache()
    attempts = []
    def fail(*args, **kwargs):
        attempts.append(1)
        raise IndexFailure("embedding credits exhausted")
    monkeypatch.setattr(index, "search_similar", fail)
    for _ in range(2):
        with query_trace(90):
            for _ in range(2):
                with pytest.raises(IndexFailure, match="credits exhausted"):
                    cached_vector_search(cache, index, store, caller, TENANT_A_ENTITIES, "arrival")
    assert len(attempts) == 2
