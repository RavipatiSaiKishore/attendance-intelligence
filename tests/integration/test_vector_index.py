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
from app.stores.metadata.models import AttendanceRecordRow
from app.stores.metadata.store import MetadataStore
from app.stores.vector.embedding import LocalEmbedder
from app.stores.vector.index import COLLECTION, VectorIndex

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
