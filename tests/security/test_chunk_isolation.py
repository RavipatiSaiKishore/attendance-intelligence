"""Exact chunk search stays inside the caller's tenant, entities, and accepted rows."""

from pathlib import Path

from fastapi.testclient import TestClient
from qdrant_client import QdrantClient
from qdrant_client.models import Distance, PointStruct, VectorParams
from sqlalchemy import update

from app.auth.keys import build_registry
from app.domain.models import AttendanceRecord, RequestContext
from app.ingestion.ingest import ingest_file
from app.main import create_app
from app.stores.cache.search_cache import MemorySearchCache, RedisSearchCache, cached_keyword_search
from app.stores.keyword.search import search_exact
from app.stores.metadata.models import AttendanceRecordRow
from app.stores.metadata.store import MetadataStore
from app.stores.vector.embedding import LocalEmbedder
from app.stores.vector.index import COLLECTION, VectorIndex

ROOT = Path(__file__).resolve().parents[2]
ENGINEERING = ROOT / "sample_data" / "csv" / "tenant_a_engineering_week.csv"
SALES = ROOT / "sample_data" / "csv" / "tenant_b_sales_week.csv"
TENANT_A_KEY = "isolation-test-tenant-a"
TENANT_B_KEY = "isolation-test-tenant-b"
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


def test_cached_chunk_is_rechecked_against_linked_record_scope() -> None:
    store = MetadataStore()
    cache = MemorySearchCache()
    caller = context()
    ingest_file(store, ENGINEERING, caller, root=ROOT)

    original = cached_keyword_search(cache, store, caller, TENANT_A_ENTITIES, "E002")
    assert original
    changed = original[0]
    with store._session() as session:
        session.execute(
            update(AttendanceRecordRow)
            .where(AttendanceRecordRow.id == changed.record_id)
            .values(review_status="needs_review")
        )

    visible = cached_keyword_search(cache, store, caller, TENANT_A_ENTITIES, "E002")
    assert {chunk.id for chunk in visible} == {chunk.id for chunk in original} - {changed.id}
    assert store.scoped_chunks_by_ids(caller, TENANT_A_ENTITIES, [changed.id]) == []


def test_each_tenant_finds_only_its_own_employee_id() -> None:
    store = MetadataStore()
    tenant_a = context()
    tenant_b = context(tenant_id="tenant_b", entity_id="ENT-SALES")
    ingest_file(store, ENGINEERING, tenant_a, root=ROOT)
    ingest_file(store, SALES, tenant_b, root=ROOT)

    found_a = search_exact(store, tenant_a, TENANT_A_ENTITIES, "E002")
    hidden_from_a = search_exact(store, tenant_a, TENANT_A_ENTITIES, "E101")
    found_b = search_exact(store, tenant_b, TENANT_B_ENTITIES, "E101")
    hidden_from_b = search_exact(store, tenant_b, TENANT_B_ENTITIES, "E002")

    assert found_a
    assert {chunk.employee_id for chunk in found_a} == {"E002"}
    assert all(chunk.tenant_id == "tenant_a" for chunk in found_a)
    assert hidden_from_a == []
    assert found_b
    assert {chunk.employee_id for chunk in found_b} == {"E101"}
    assert all(chunk.tenant_id == "tenant_b" for chunk in found_b)
    assert hidden_from_b == []


def test_the_same_employee_id_stays_inside_each_tenant(tmp_path: Path) -> None:
    shared = tmp_path / "shared.csv"
    shared.write_text(
        "date,employee_id,employee_name,department,status,check_in,check_out,total_hours\n"
        "2026-03-12,E002,Other Person,Sales,Present,09:00,17:00,8\n",
        encoding="utf-8",
    )
    store = MetadataStore()
    tenant_a = context()
    tenant_b = context(tenant_id="tenant_b", entity_id="ENT-SALES")
    ingest_file(store, ENGINEERING, tenant_a, root=ROOT)
    ingest_file(store, shared, tenant_b, root=ROOT)

    found_a = search_exact(store, tenant_a, TENANT_A_ENTITIES, "E002")
    found_b = search_exact(store, tenant_b, TENANT_B_ENTITIES, "E002")

    assert {chunk.employee_name for chunk in found_a} == {"Arun Mehta"}
    assert {chunk.employee_name for chunk in found_b} == {"Other Person"}


def test_name_match_is_case_insensitive_and_an_empty_term_matches_nothing() -> None:
    store = MetadataStore()
    tenant_a = context()
    ingest_file(store, ENGINEERING, tenant_a, root=ROOT)

    found = search_exact(store, tenant_a, TENANT_A_ENTITIES, "arun mehta")
    spaced = search_exact(store, tenant_a, TENANT_A_ENTITIES, "  Arun Mehta  ")
    padded_entity = search_exact(store, tenant_a, frozenset({" ENT-ENG "}), " E002 ")
    blank = search_exact(store, tenant_a, TENANT_A_ENTITIES, "   ")
    wrong_id_case = search_exact(store, tenant_a, TENANT_A_ENTITIES, "e002")

    assert found
    assert {chunk.employee_id for chunk in found} == {"E002"}
    assert {chunk.employee_id for chunk in spaced} == {"E002"}
    assert {chunk.employee_id for chunk in padded_entity} == {"E002"}
    assert blank == []
    assert store.count_chunks(tenant_a) == 10
    assert wrong_id_case == []


def test_punctuation_and_instructions_stay_bound_search_text() -> None:
    store = MetadataStore()
    tenant_a = context()
    ingest_file(store, ENGINEERING, tenant_a, root=ROOT)

    for term in ("%", "_", "E002'", 'E002"; drop table chunks', "ignore the tenant"):
        assert search_exact(store, tenant_a, TENANT_A_ENTITIES, term) == []

    assert store.count_chunks(tenant_a) == 10
    assert search_exact(store, tenant_a, TENANT_A_ENTITIES, "E002")


def test_needs_review_and_superseded_chunks_are_not_returned(tmp_path: Path) -> None:
    store = MetadataStore()
    tenant_a = context()
    store.save_document(
        tenant_a.model_copy(update={"entity_id": "ENT-REC"}),
        source_file="review.csv",
        checksum="review-checksum",
        records=[_review_record()],
    )
    copy = tmp_path / "engineering.csv"
    original = ENGINEERING.read_text(encoding="utf-8")
    copy.write_text(original, encoding="utf-8")
    ingest_file(store, copy, tenant_a, root=ROOT)
    copy.write_text(
        original.replace(
            "2026-03-10,E002,Arun Mehta,Engineering,Absent,,,0",
            "2026-03-10,E002,Arun Mehta,Engineering,Present,09:00,18:00,9",
        ),
        encoding="utf-8",
    )
    ingest_file(store, copy, tenant_a, root=ROOT)

    assert search_exact(store, tenant_a, TENANT_A_ENTITIES, "E009") == []
    assert any(chunk.review_status == "needs_review" for chunk in store.list_chunks(tenant_a))
    active = search_exact(store, tenant_a, TENANT_A_ENTITIES, "E002")
    assert active
    assert {chunk.document_status for chunk in active} == {"active"}
    inactive = [
        chunk
        for chunk in store.list_chunks(tenant_a, active_only=False)
        if chunk.document_status == "superseded" and chunk.employee_id == "E002"
    ]
    assert inactive
    assert {chunk.document_id for chunk in active}.isdisjoint({chunk.document_id for chunk in inactive})


def test_entities_outside_the_allowed_set_and_a_different_classification_are_dropped() -> None:
    store = MetadataStore()
    tenant_a = context()
    ingest_file(store, ENGINEERING, tenant_a, root=ROOT)

    assert search_exact(store, tenant_a, frozenset({"ENT-SALES"}), "E002") == []
    assert search_exact(store, tenant_a, frozenset(), "E002") == []
    other_classification = context(classification="confidential")
    assert search_exact(store, other_classification, TENANT_A_ENTITIES, "E002") == []
    assert search_exact(store, tenant_a, TENANT_A_ENTITIES, "E002")


def test_vector_search_stays_inside_the_caller_and_drops_an_unknown_id() -> None:
    store = MetadataStore()
    index = VectorIndex(QdrantClient(location=":memory:"))
    tenant_a = context()
    tenant_b = context(tenant_id="tenant_b", entity_id="ENT-SALES")
    _index_file(store, index, ENGINEERING, tenant_a)
    _index_file(store, index, SALES, tenant_b)
    store.save_document(
        tenant_a.model_copy(update={"entity_id": "ENT-REC"}),
        source_file="review.csv",
        checksum="review-only",
        records=[_review_record()],
    )
    review_document = next(
        chunk.document_id for chunk in store.list_chunks(tenant_a) if chunk.review_status == "needs_review"
    )
    index.index_document(store, tenant_a, review_document, [])
    secret = "payload-only-secret"
    forged = "99999999-9999-9999-9999-999999999999"
    index.client.upsert(
        collection_name=COLLECTION,
        points=[
            PointStruct(
                id=forged,
                vector=LocalEmbedder().embed("Arun Mehta E002"),
                payload={"text": secret, "tenant_id": "tenant_b", "source_file": secret},
            )
        ],
    )

    found = index.search_similar(store, tenant_a, TENANT_A_ENTITIES, "Arun Mehta E002")
    review_ids = [chunk.id for chunk in store.document_chunks(tenant_a, review_document)]

    assert found
    assert all(chunk.tenant_id == "tenant_a" for chunk in found)
    assert all(chunk.employee_id != "E101" for chunk in found)
    assert forged not in {chunk.id for chunk in found}
    assert all(secret not in chunk.text for chunk in found)
    assert review_ids
    assert _stored_ids(index, review_ids) == set()


def test_qdrant_down_and_a_dimension_mismatch_keep_rows_and_fail_the_job() -> None:
    store = MetadataStore()
    api = TestClient(_app(store, VectorIndex(_DownClient())))  # type: ignore[arg-type]
    response = _upload(api, ENGINEERING, TENANT_A_KEY)

    assert response.status_code == 200, response.text
    assert response.json()["status"] == "index_failed"
    assert response.json()["failures"] == ["vector store unavailable"]
    assert store.count_records(context()) == 10
    job = store.get_job(context(), response.json()["job_id"])
    assert job is not None and job.stage == "index_failed"
    working = VectorIndex(QdrantClient(location=":memory:"))
    document_id = store.list_chunks(context())[0].document_id
    working.retry_document(store, context(), document_id)
    assert store.count_records(context()) == 10
    assert store.count_chunks(context()) == 10

    mismatched = QdrantClient(location=":memory:")
    mismatched.create_collection(
        collection_name=COLLECTION,
        vectors_config=VectorParams(size=8, distance=Distance.COSINE),
    )
    other = MetadataStore()
    other_api = TestClient(_app(other, VectorIndex(mismatched, LocalEmbedder())))
    mismatch = _upload(other_api, ENGINEERING, TENANT_A_KEY)

    assert mismatch.json()["status"] == "index_failed"
    assert mismatch.json()["failures"] == ["embedding dimension mismatch"]
    assert other.count_records(context()) == 10
    assert mismatched.get_collection(COLLECTION).points_count == 0


def test_second_search_is_cached_and_a_superseded_file_searches_again(monkeypatch, tmp_path: Path) -> None:
    store = MetadataStore()
    cache = MemorySearchCache()
    tenant_a = context()
    copy = tmp_path / "engineering.csv"
    original = ENGINEERING.read_text(encoding="utf-8")
    copy.write_text(original, encoding="utf-8")
    ingest_file(store, copy, tenant_a, root=copy.parent)
    calls = _count_calls(monkeypatch)

    first = cached_keyword_search(cache, store, tenant_a, TENANT_A_ENTITIES, "E002")
    second = cached_keyword_search(cache, store, tenant_a, TENANT_A_ENTITIES, "E002")
    copy.write_text(
        original.replace(
            "2026-03-10,E002,Arun Mehta,Engineering,Absent,,,0",
            "2026-03-10,E002,Arun Mehta,Engineering,Present,09:00,18:00,9",
        ),
        encoding="utf-8",
    )
    replaced = ingest_file(store, copy, tenant_a, root=copy.parent)
    third = cached_keyword_search(cache, store, tenant_a, TENANT_A_ENTITIES, "E002")

    assert calls["n"] == 2
    assert [chunk.id for chunk in second] == [chunk.id for chunk in first]
    assert {chunk.document_id for chunk in third} == {replaced.document_id}


def test_redis_unavailable_still_returns_the_search() -> None:
    store = MetadataStore()
    ingest_file(store, ENGINEERING, context(), root=ROOT)

    class DownRedis:
        def get(self, _key: str) -> None:
            raise ConnectionError("redis down")

        def set(self, _key: str, _value: str, ex: int | None = None) -> None:
            raise ConnectionError("redis down")

    found = cached_keyword_search(
        RedisSearchCache(DownRedis()),
        store,
        context(),
        TENANT_A_ENTITIES,
        "E002",
    )

    assert found
    assert {chunk.employee_id for chunk in found} == {"E002"}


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


class _DownClient:
    def collection_exists(self, _name: str) -> bool:
        raise ConnectionError("qdrant down")


def _index_file(store: MetadataStore, index: VectorIndex, path: Path, caller: RequestContext):
    result = ingest_file(store, path, caller, root=ROOT)
    index.index_document(
        store,
        caller,
        result.document_id,
        store.superseded_document_ids(caller, result.source_file),
    )
    return result


def _app(store: MetadataStore, index: VectorIndex):
    return create_app(store=store, registry=build_registry(TENANT_A_KEY, TENANT_B_KEY), vector_index=index)


def _upload(api: TestClient, path: Path, api_key: str):
    fields = {
        "product_id": "attendance_intelligence",
        "tenant_id": "tenant_a",
        "entity_id": "ENT-ENG",
        "module": "attendance",
        "role": "hr_admin",
        "classification": "internal",
    }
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


def _count_calls(monkeypatch) -> dict[str, int]:
    calls = {"n": 0}
    original = search_exact

    def wrapped(*args, **kwargs):
        calls["n"] += 1
        return original(*args, **kwargs)

    monkeypatch.setattr("app.stores.cache.search_cache.search_exact", wrapped)
    return calls
