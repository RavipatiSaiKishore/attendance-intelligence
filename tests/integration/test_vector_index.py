"""Accepted chunks are embedded after commit. SQLite still decides who may see them."""

from pathlib import Path

from fastapi.testclient import TestClient
from qdrant_client import QdrantClient
from qdrant_client.models import Distance, PointStruct, VectorParams
from sqlalchemy import update

from app.auth.keys import build_registry
from app.domain.models import AttendanceRecord, RequestContext
from app.ingestion.ingest import ingest_file
from app.main import create_app
from app.stores.cache.search_cache import MemorySearchCache, cached_vector_search
from app.stores.metadata.models import AttendanceRecordRow
from app.stores.metadata.store import MetadataStore
from app.stores.vector.embedding import EmbeddingFailure, LocalEmbedder, OpenRouterEmbedder
from app.stores.vector.index import COLLECTION, IndexFailure, VectorIndex
import pytest

ROOT = Path(__file__).resolve().parents[2]
ENGINEERING = ROOT / "sample_data" / "csv" / "tenant_a_engineering_week.csv"
SALES = ROOT / "sample_data" / "csv" / "tenant_b_sales_week.csv"
TENANT_A_KEY = "vector-test-tenant-a"
TENANT_B_KEY = "vector-test-tenant-b"
TENANT_A_ENTITIES = frozenset({"ENT-ENG", "ENT-FIN", "ENT-HR", "ENT-FAC", "ENT-REC"})
TENANT_B_ENTITIES = frozenset({"ENT-SALES"})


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


def scope(tenant_id: str = "tenant_a", entity_id: str = "ENT-ENG") -> dict[str, str]:
    return {
        "product_id": "attendance_intelligence",
        "tenant_id": tenant_id,
        "entity_id": entity_id,
        "module": "attendance",
        "role": "hr_admin",
        "classification": "internal",
    }


class DownClient:
    def collection_exists(self, _name: str) -> bool:
        raise ConnectionError("qdrant down")


class CountingEmbedder(LocalEmbedder):
    def __init__(self) -> None:
        self.calls = 0

    def embed(self, text: str) -> list[float]:
        self.calls += 1
        return super().embed(text)


class FailAfter(LocalEmbedder):
    def __init__(self, fail_on: int) -> None:
        self.fail_on = fail_on
        self.calls = 0

    def embed(self, text: str) -> list[float]:
        self.calls += 1
        if self.calls == self.fail_on:
            raise RuntimeError("embed broke")
        return super().embed(text)


def test_shared_wording_stays_inside_the_caller_tenant() -> None:
    store = MetadataStore()
    index = VectorIndex(QdrantClient(location=":memory:"))
    tenant_a = context()
    tenant_b = context(tenant_id="tenant_b", entity_id="ENT-SALES")
    _index_file(store, index, ENGINEERING, tenant_a)
    _index_file(store, index, SALES, tenant_b)

    found = index.search_similar(store, tenant_a, TENANT_A_ENTITIES, "Arun Mehta E002")
    hidden = index.search_similar(store, tenant_b, TENANT_B_ENTITIES, "Arun Mehta E002")

    assert found
    assert found[0].employee_id == "E002"
    assert all(chunk.tenant_id == "tenant_a" for chunk in found)
    assert all(chunk.tenant_id == "tenant_b" for chunk in hidden)
    assert all(chunk.employee_id != "E002" for chunk in hidden)


def test_empty_question_does_not_search() -> None:
    store = MetadataStore()
    embedder = CountingEmbedder()
    index = VectorIndex(QdrantClient(location=":memory:"), embedder)
    tenant_a = context()
    _index_file(store, index, ENGINEERING, tenant_a)
    calls = embedder.calls

    assert index.search_similar(store, tenant_a, TENANT_A_ENTITIES, "   ") == []
    assert embedder.calls == calls


def test_hosted_index_uses_minimized_documents_and_scoped_queries(monkeypatch, tmp_path):
    adapter = OpenRouterEmbedder("test-key", "qwen/qwen3-embedding-8b", 4096, 5)
    inputs = []
    def embed(text):
        inputs.append(text)
        return [1.0] + [0.0] * 4095
    monkeypatch.setattr(adapter, "_request", embed)
    store = MetadataStore()
    client = QdrantClient(path=str(tmp_path / "qdrant"))
    index = VectorIndex(client, adapter)
    try:
        a = context()
        b = context(tenant_id="tenant_b", entity_id="ENT-SALES")
        _index_file(store, index, ENGINEERING, a)
        _index_file(store, index, SALES, b)
        assert index.collection != COLLECTION
        assert index.index_schema_status() == "schema_ready"
        assert all("Arun" not in text and ".csv" not in text and "tenant_" not in text for text in inputs)
        prior = len(inputs)
        index.backfill_scope(store, a, TENANT_A_ENTITIES)
        assert len(inputs) == prior
        found = index.search_similar(store, a, TENANT_A_ENTITIES, "remote workers Arun E002")
        assert found and all(chunk.tenant_id == "tenant_a" for chunk in found)
        assert "Arun" not in inputs[-1] and "E002" not in inputs[-1]
        cache = MemorySearchCache()
        cached_vector_search(cache, index, store, a, TENANT_A_ENTITIES, "remote workers")
        prior = len(inputs)
        cached_vector_search(cache, index, store, a, TENANT_A_ENTITIES, "remote workers")
        assert len(inputs) == prior
        cached_vector_search(cache, index, store, a, TENANT_A_ENTITIES, "working from home")
        assert len(inputs) == prior
        old_revision = index.verified_scope_revision(store, a, TENANT_A_ENTITIES)
        # A missing point cannot trigger a paid query or a partial semantic result.
        client.delete(collection_name=index.collection, points_selector=[found[0].id])
        prior = len(inputs)
        with pytest.raises(IndexFailure, match="index not ready"):
            cached_vector_search(cache, index, store, a, TENANT_A_ENTITIES, "remote workers")
        assert len(inputs) == prior
        counts = index.backfill_scope(store, a, TENANT_A_ENTITIES)
        assert counts == {"attempted": 1, "succeeded": 1, "skipped": 9}
        assert index.verified_scope_revision(store, a, TENANT_A_ENTITIES) != old_revision
        prior = len(inputs)
        assert cached_vector_search(cache, index, store, a, TENANT_A_ENTITIES, "remote workers")
        assert len(inputs) == prior + 1
    finally:
        client.close()


def test_hosted_partial_ingest_retry_preserves_records_and_readiness(monkeypatch):
    store = MetadataStore()
    adapter = OpenRouterEmbedder("test-key", "qwen/qwen3-embedding-8b", 4096, 5)
    index = VectorIndex(QdrantClient(location=":memory:"), adapter)
    calls = []
    def respond(text):
        calls.append(text)
        if len(calls) == 3:
            raise EmbeddingFailure("embedding rate limited")
        return [1.0] + [0.0] * 4095
    monkeypatch.setattr(adapter, "_request", respond)
    with TestClient(_app(store, index)) as api:
        failed = _upload(api, ENGINEERING, TENANT_A_KEY, scope()).json()
        assert failed["status"] == "index_failed"
        assert failed["failures"] == ["embedding rate limited"]
        assert store.count_records(context()) == 10
        assert index.client.count(index.collection, exact=True).count == 2
        prior = len(calls)
        with pytest.raises(IndexFailure, match="index not ready"):
            index.search_similar(store, context(), TENANT_A_ENTITIES, "remote work")
        assert len(calls) == prior
        retry = _upload(api, ENGINEERING, TENANT_A_KEY, scope()).json()
        assert retry["status"] == "unchanged"
        assert store.count_records(context()) == 10
        assert len(calls) - prior == 8
        assert index.client.count(index.collection, exact=True).count == 10
        assert index.verified_scope_revision(store, context(), TENANT_A_ENTITIES)


def test_qdrant_down_keeps_rows_and_marks_the_job() -> None:
    store = MetadataStore()
    index = VectorIndex(DownClient())  # type: ignore[arg-type]
    api = TestClient(_app(store, index))
    response = _upload(api, ENGINEERING, TENANT_A_KEY, scope())
    tenant_a = context()

    assert response.status_code == 200, response.text
    assert response.json()["status"] == "index_failed"
    assert response.json()["failures"] == ["vector store unavailable"]
    assert store.count_records(tenant_a) == 10
    assert TENANT_A_KEY not in response.text
    job = store.get_job(tenant_a, response.json()["job_id"])
    assert job is not None
    assert job.stage == "index_failed"
    assert job.error_text == "vector store unavailable"

    working = VectorIndex(QdrantClient(location=":memory:"))
    document_id = store.list_chunks(tenant_a)[0].document_id
    before = store.count_records(tenant_a)
    working.retry_document(store, tenant_a, document_id)
    found = working.search_similar(store, tenant_a, TENANT_A_ENTITIES, "Arun Mehta E002")

    assert store.count_records(tenant_a) == before
    assert found[0].employee_id == "E002"


def test_embedding_failure_retries_from_the_first_missing_point() -> None:
    store = MetadataStore()
    failing = VectorIndex(QdrantClient(location=":memory:"), FailAfter(fail_on=2))
    api = TestClient(_app(store, failing))
    response = _upload(api, ENGINEERING, TENANT_A_KEY, scope())
    tenant_a = context()
    chunks = store.list_chunks(tenant_a)

    assert response.json()["status"] == "index_failed"
    assert response.json()["failures"] == ["embedding failed"]
    assert store.count_records(tenant_a) == 10
    chunks = store.document_chunks(tenant_a, chunks[0].document_id)
    assert _stored_ids(failing, [chunks[0].id]) == {chunks[0].id}
    assert _stored_ids(failing, [chunks[1].id]) == set()

    working = VectorIndex(failing.client, LocalEmbedder())
    before = store.count_records(tenant_a)
    retry_api = TestClient(_app(store, working))
    retry = _upload(retry_api, ENGINEERING, TENANT_A_KEY, scope())
    assert retry.status_code == 200 and retry.json()["status"] == "unchanged"

    assert store.count_records(tenant_a) == before
    assert store.count_chunks(tenant_a) == 10
    assert _stored_ids(working, [chunk.id for chunk in chunks]) == {chunk.id for chunk in chunks}


def test_dimension_mismatch_does_not_write_into_the_collection() -> None:
    client = QdrantClient(location=":memory:")
    client.create_collection(
        collection_name=COLLECTION,
        vectors_config=VectorParams(size=8, distance=Distance.COSINE),
    )
    store = MetadataStore()
    index = VectorIndex(client, LocalEmbedder())
    api = TestClient(_app(store, index))
    response = _upload(api, ENGINEERING, TENANT_A_KEY, scope())

    assert response.json()["status"] == "index_failed"
    assert response.json()["failures"] == ["embedding dimension mismatch"]
    assert store.count_records(context()) == 10
    assert client.get_collection(COLLECTION).config.params.vectors.size == 8
    assert client.get_collection(COLLECTION).points_count == 0


def test_unchanged_upload_does_not_embed_again() -> None:
    embedder = CountingEmbedder()
    store = MetadataStore()
    api = TestClient(_app(store, VectorIndex(QdrantClient(location=":memory:"), embedder)))
    first = _upload(api, ENGINEERING, TENANT_A_KEY, scope())
    calls_after_first = embedder.calls
    second = _upload(api, ENGINEERING, TENANT_A_KEY, scope())

    assert first.json()["status"] == "completed"
    assert second.json()["status"] == "unchanged"
    assert calls_after_first == 10
    assert embedder.calls == 10


def test_unchanged_upload_repairs_a_reset_vector_store_with_current_evidence() -> None:
    store = MetadataStore()
    first_index = VectorIndex(QdrantClient(location=":memory:"))
    with TestClient(_app(store, first_index)) as api:
        assert _upload(api, ENGINEERING, TENANT_A_KEY, scope()).json()["status"] == "completed"
    chunks = store.list_chunks(context())
    revoked = next(chunk for chunk in chunks if chunk.employee_id == "E002")
    with store._session() as session:
        session.execute(update(AttendanceRecordRow).where(AttendanceRecordRow.id == revoked.record_id).values(
            classification="restricted",
        ))
    fresh_index = VectorIndex(QdrantClient(location=":memory:"))
    with TestClient(_app(store, fresh_index)) as api:
        retried = _upload(api, ENGINEERING, TENANT_A_KEY, scope())
    assert retried.status_code == 200 and retried.json()["status"] == "unchanged"
    assert store.count_records(context()) == 10
    assert _stored_ids(fresh_index, [chunk.id for chunk in chunks]) == {chunk.id for chunk in chunks} - {revoked.id}


def test_replaced_document_drops_old_points_before_the_new_chunks_are_searchable(tmp_path: Path) -> None:
    store = MetadataStore()
    index = VectorIndex(QdrantClient(location=":memory:"))
    tenant_a = context()
    copy = tmp_path / "engineering.csv"
    original = ENGINEERING.read_text(encoding="utf-8")
    copy.write_text(original, encoding="utf-8")
    created = _index_file(store, index, copy, tenant_a)
    old_ids = [chunk.id for chunk in store.document_chunks(tenant_a, created.document_id)]
    copy.write_text(
        original.replace(
            "2026-03-10,E002,Arun Mehta,Engineering,Absent,,,0",
            "2026-03-10,E002,Arun Mehta,Engineering,Present,09:00,18:00,9",
        ),
        encoding="utf-8",
    )
    replaced = _index_file(store, index, copy, tenant_a)
    found = index.search_similar(store, tenant_a, TENANT_A_ENTITIES, "Arun Mehta E002")

    assert replaced.status == "replaced"
    assert _stored_ids(index, old_ids) == set()
    assert found
    assert {chunk.document_id for chunk in found} == {replaced.document_id}


def test_a_point_sqlite_cannot_see_is_dropped_and_needs_review_is_not_embedded() -> None:
    store = MetadataStore()
    index = VectorIndex(QdrantClient(location=":memory:"))
    tenant_a = context()
    _index_file(store, index, ENGINEERING, tenant_a)
    secret = "payload-only-secret"
    index.client.upsert(
        collection_name=COLLECTION,
        points=[
            PointStruct(
                id="99999999-9999-9999-9999-999999999999",
                vector=LocalEmbedder().embed("Arun Mehta E002"),
                payload={
                    "product_id": "attendance_intelligence",
                    "tenant_id": "tenant_a",
                    "entity_id": "ENT-ENG",
                    "module": "attendance",
                    "classification": "internal",
                    "document_id": "forged",
                    "source_file": secret,
                    "source_page_or_row": secret,
                    "text": secret,
                },
            )
        ],
    )
    found = index.search_similar(store, tenant_a, TENANT_A_ENTITIES, "Arun Mehta E002")
    store.save_document(
        tenant_a.model_copy(update={"entity_id": "ENT-REC"}),
        source_file="review.csv",
        checksum="review-only",
        records=[_review_record()],
    )
    review_id = store.list_chunks(tenant_a)
    review_document = next(chunk.document_id for chunk in review_id if chunk.review_status == "needs_review")
    index.index_document(store, tenant_a, review_document, [])

    assert "99999999-9999-9999-9999-999999999999" not in {chunk.id for chunk in found}
    assert all(secret not in chunk.text for chunk in found)
    assert all(secret not in chunk.source_file for chunk in found)
    review_chunks = [chunk for chunk in store.document_chunks(tenant_a, review_document)]
    assert review_chunks
    assert _stored_ids(index, [chunk.id for chunk in review_chunks]) == set()


def _index_file(store: MetadataStore, index: VectorIndex, path: Path, caller: RequestContext):
    result = ingest_file(store, path, caller, root=ROOT if path.is_relative_to(ROOT) else path.parent)
    if result.status != "unchanged":
        index.index_document(
            store,
            caller,
            result.document_id,
            store.superseded_document_ids(caller, result.source_file),
        )
    return result


def _app(store: MetadataStore, index: VectorIndex):
    return create_app(store=store, registry=build_registry(TENANT_A_KEY, TENANT_B_KEY), vector_index=index)


def _upload(api: TestClient, path: Path, api_key: str, fields: dict[str, str]):
    with path.open("rb") as handle:
        return api.post(
            "/ingest",
            headers={"X-API-Key": api_key},
            files={"file": (path.name, handle, "text/csv")},
            data=fields,
        )


def _stored_ids(index: VectorIndex, chunk_ids: list[str]) -> set[str]:
    if not chunk_ids or not index.client.collection_exists(COLLECTION):
        return set()
    return {str(record.id) for record in index.client.retrieve(collection_name=COLLECTION, ids=chunk_ids)}


def _review_record() -> AttendanceRecord:
    return AttendanceRecord(
        attendance_date="2026-03-12",
        employee_id="E009",
        employee_name="Lila Fernandes",
        department="Reception",
        entity_id="ENT-REC",
        status="present",
        check_in=None,
        check_out=None,
        total_hours=None,
        source_file="review.csv",
        source_page_or_row="page 1, line 3",
        extraction_confidence=0.42,
        review_status="needs_review",
        product_id="attendance_intelligence",
        tenant_id="tenant_a",
        module="attendance",
        classification="internal",
    )


def test_hosted_backfill_repairs_invalid_stored_vector_with_unchanged_payload(monkeypatch):
    store = MetadataStore()
    adapter = OpenRouterEmbedder("test-key", "qwen/qwen3-embedding-8b", 4096, 5)
    calls = []
    def respond(text):
        calls.append(text)
        return [1.0] + [0.0] * 4095
    monkeypatch.setattr(adapter, "_request", respond)
    index = VectorIndex(QdrantClient(location=":memory:"), adapter)
    caller = context()
    _index_file(store, index, ENGINEERING, caller)
    point_id = store.scoped_chunk_ids(caller, TENANT_A_ENTITIES, None)[0]
    [point] = index.client.retrieve(index.collection, [point_id])
    index.client.upsert(index.collection, [PointStruct(id=point.id, vector=[0.0] * 4096, payload=point.payload)])
    previous_calls = len(calls)
    with pytest.raises(IndexFailure, match="index not ready"):
        index.verified_scope_revision(store, caller, TENANT_A_ENTITIES, verify_vectors=True)
    result = index.backfill_scope(store, caller, TENANT_A_ENTITIES)
    assert result == {"attempted": 1, "succeeded": 1, "skipped": 9}
    assert len(calls) == previous_calls + 1
    assert index.verified_scope_revision(store, caller, TENANT_A_ENTITIES, verify_vectors=True)


def test_hosted_supersession_mid_embedding_does_not_publish_old_point(monkeypatch, tmp_path):
    store = MetadataStore()
    caller = context()
    adapter = OpenRouterEmbedder("test-key", "qwen/qwen3-embedding-8b", 4096, 5)
    index = VectorIndex(QdrantClient(location=":memory:"), adapter)
    path = tmp_path / "changing.csv"
    original = ENGINEERING.read_text(encoding="utf-8")
    path.write_text(original, encoding="utf-8")
    old = ingest_file(store, path, caller, root=tmp_path)
    replacement = []
    def respond(text):
        if not replacement:
            path.write_text(original.replace("09:08,18:00,8.87", "09:18,18:00,8.7"), encoding="utf-8")
            replacement.append(ingest_file(store, path, caller, root=tmp_path))
        return [1.0] + [0.0] * 4095
    monkeypatch.setattr(adapter, "_request", respond)
    with pytest.raises(IndexFailure, match="corpus changed"):
        index.index_document(store, caller, old.document_id, [])
    assert index.client.count(index.collection, exact=True).count == 0
    index.index_document(store, caller, replacement[0].document_id, [old.document_id])
    assert store.count_records(caller) == 10
    assert index.client.count(index.collection, exact=True).count == 10
    assert index.verified_scope_revision(store, caller, TENANT_A_ENTITIES, verify_vectors=True)


def test_separate_demo_migration_copies_and_resumes_without_embedding(monkeypatch):
    from scripts.migrate_local_semantic_demo import copy_collection, copy_database
    from sqlalchemy import create_engine, select
    from app.stores.metadata.models import DocumentRow

    caller = context()
    source = MetadataStore()
    adapter = OpenRouterEmbedder("test-key", "qwen/qwen3-embedding-8b", 4096, 5)
    monkeypatch.setattr(adapter, "_request", lambda _: [1.0] + [0.0] * 4095)
    index = VectorIndex(QdrantClient(location=":memory:"), adapter)
    _index_file(source, index, ENGINEERING, caller)
    ids = source.scoped_chunk_ids(caller, TENANT_A_ENTITIES, None)
    destination = create_engine("sqlite:///:memory:")
    target_vectors = QdrantClient(location=":memory:")
    try:
        report = copy_database(source.engine, destination)
        assert report["attendance_records"]["rows"] == 10
        assert copy_database(source.engine, destination) == report
        original = copy_collection(index.client, target_vectors, index, ids)
        assert original["copied"] == original["verified"] == 10
        resumed = copy_collection(index.client, target_vectors, index, ids)
        assert resumed["copied"] == 0 and resumed["verified"] == 10
        with destination.begin() as connection:
            connection.execute(update(DocumentRow).values(source_file="different.csv"))
        with pytest.raises(RuntimeError, match="Destination contains different data"):
            copy_database(source.engine, destination)
        [point] = target_vectors.retrieve(index.collection, [ids[0]], with_vectors=True)
        target_vectors.upsert(index.collection, [PointStruct(id=point.id, vector=point.vector, payload={**point.payload, "document_version": 999})])
        with pytest.raises(RuntimeError, match="Destination point differs"):
            copy_collection(index.client, target_vectors, index, ids)
        assert adapter.calls == 0
    finally:
        destination.dispose(); target_vectors.close(); index.client.close(); source.engine.dispose()


def test_hosted_cache_refuses_corrupt_vector_and_detects_changed_vector(monkeypatch):
    store = MetadataStore()
    adapter = OpenRouterEmbedder("test-key", "qwen/qwen3-embedding-8b", 4096, 5)
    monkeypatch.setattr(adapter, "_request", lambda _: [1.0] + [0.0] * 4095)
    index = VectorIndex(QdrantClient(location=":memory:"), adapter)
    caller = context()
    _index_file(store, index, ENGINEERING, caller)
    cache = MemorySearchCache()
    kwargs = {"window": ("2026-03-12", "2026-03-12"), "employee_ids": ("E002",)}
    first = cached_vector_search(cache, index, store, caller, TENANT_A_ENTITIES, "arrival", **kwargs)
    revision = index.verified_scope_revision(store, caller, TENANT_A_ENTITIES, **kwargs)
    [point] = index.client.retrieve(index.collection, [first[0].id])
    index.client.upsert(index.collection, [PointStruct(id=point.id, vector=[0.0, 1.0] + [0.0] * 4094, payload=point.payload)])
    assert revision != index.verified_scope_revision(store, caller, TENANT_A_ENTITIES, **kwargs)
    index.client.upsert(index.collection, [PointStruct(id=point.id, vector=[0.0] * 4096, payload=point.payload)])
    with pytest.raises(IndexFailure, match="index not ready"):
        cached_vector_search(cache, index, store, caller, TENANT_A_ENTITIES, "arrival", **kwargs)


def test_backfill_prunes_superseded_points_in_older_model_collection(tmp_path):
    store = MetadataStore()
    index = VectorIndex(QdrantClient(location=":memory:"))
    caller = context()
    path = tmp_path / "replaced.csv"
    original = ENGINEERING.read_text(encoding="utf-8")
    path.write_text(original, encoding="utf-8")
    old = ingest_file(store, path, caller, root=tmp_path)
    index.index_document(store, caller, old.document_id, [])
    path.write_text(original.replace("09:08,18:00,8.87", "09:18,18:00,8.7"), encoding="utf-8")
    new = ingest_file(store, path, caller, root=tmp_path)
    assert old.document_id != new.document_id
    assert index.backfill_scope(store, caller, TENANT_A_ENTITIES)["succeeded"] == 10
    assert index.client.count(index.collection, exact=True).count == 10
    assert index.backfill_scope(store, caller, TENANT_A_ENTITIES)["skipped"] == 10


def test_hosted_readiness_fingerprint_ignores_cosine_normalization_roundoff(monkeypatch):
    store = MetadataStore()
    adapter = OpenRouterEmbedder("test-key", "qwen/qwen3-embedding-8b", 4096, 5)
    vector = [((i % 103) - 51) / 1000 for i in range(4096)]
    monkeypatch.setattr(adapter, "_request", lambda _: vector.copy())
    index = VectorIndex(QdrantClient(location=":memory:"), adapter)
    caller = context()
    _index_file(store, index, ENGINEERING, caller)
    window = ("2026-03-12", "2026-03-12")
    before = index.verified_scope_revision(store, caller, TENANT_A_ENTITIES, window=window)
    assert index.search_similar(store, caller, TENANT_A_ENTITIES, "check-in", window=window)
    assert index.verified_scope_revision(store, caller, TENANT_A_ENTITIES, window=window) == before
