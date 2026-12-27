"""Each accepted attendance row is stored as one scoped chunk."""

import logging
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient

from app.auth.keys import build_registry
from app.domain.models import AttendanceRecord, RequestContext
from app.ingestion.errors import IngestConflict, IngestError
from app.ingestion.ingest import PARSERS, ingest_file
from app.main import create_app
from app.stores.metadata.store import MetadataStore
from app.stores.vector.index import VectorIndex

ROOT = Path(__file__).resolve().parents[2]
ENGINEERING = ROOT / "sample_data" / "csv" / "tenant_a_engineering_week.csv"
FINANCE = ROOT / "sample_data" / "xlsx" / "tenant_a_finance_week.xlsx"
RAW_EMAIL = "kavya.iyer@northwind.example"
TENANT_A_KEY = "chunk-test-tenant-a"
TENANT_B_KEY = "chunk-test-tenant-b"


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


def test_engineering_csv_creates_one_chunk_per_row_and_a_repeat_does_not() -> None:
    store = MetadataStore()
    tenant_a = context()
    first = ingest_file(store, ENGINEERING, tenant_a, root=ROOT)
    second = ingest_file(store, ENGINEERING, tenant_a, root=ROOT)
    chunks = store.list_chunks(tenant_a)

    assert first.record_count == 10
    assert second.status == "unchanged"
    assert len(chunks) == 10
    assert store.count_chunks(tenant_a) == 10
    assert {chunk.employee_id for chunk in chunks} == {"E001", "E002"}
    assert all(chunk.record_id is not None for chunk in chunks)
    assert all(chunk.tenant_id == "tenant_a" for chunk in chunks)
    assert all(chunk.entity_id == "ENT-ENG" for chunk in chunks)
    assert all(chunk.product_id == "attendance_intelligence" for chunk in chunks)
    assert all(chunk.module == "attendance" for chunk in chunks)
    assert all(chunk.classification == "internal" for chunk in chunks)
    assert all(chunk.document_status == "active" for chunk in chunks)
    assert all(chunk.source_file.endswith("tenant_a_engineering_week.csv") for chunk in chunks)
    assert all("E001" in chunk.text or "E002" in chunk.text for chunk in chunks)


def test_words_in_the_file_do_not_choose_the_chunk_tenant(tmp_path: Path) -> None:
    planted = tmp_path / "planted.csv"
    planted.write_text(
        "date,employee_id,employee_name,department,status,check_in,check_out,total_hours\n"
        "2026-03-09,E777,Pat Example,tenant_b,Present,09:00,17:00,8\n",
        encoding="utf-8",
    )
    store = MetadataStore()
    ingest_file(store, planted, context(), root=ROOT)
    chunks = store.list_chunks(context())

    assert len(chunks) == 1
    assert chunks[0].tenant_id == "tenant_a"
    assert "tenant_b" in chunks[0].text
    assert store.list_chunks(context(tenant_id="tenant_b", entity_id="ENT-SALES")) == []


def test_replaced_file_keeps_the_old_chunks_inactive(tmp_path: Path) -> None:
    copy = tmp_path / "engineering.csv"
    original = ENGINEERING.read_text(encoding="utf-8")
    copy.write_text(original, encoding="utf-8")
    store = MetadataStore()
    tenant_a = context()
    ingest_file(store, copy, tenant_a, root=ROOT)
    copy.write_text(
        original.replace(
            "2026-03-10,E002,Arun Mehta,Engineering,Absent,,,0",
            "2026-03-10,E002,Arun Mehta,Engineering,Present,09:00,18:00,9",
        ),
        encoding="utf-8",
    )
    replaced = ingest_file(store, copy, tenant_a, root=ROOT)
    active = store.list_chunks(tenant_a)
    inactive = [chunk for chunk in store.list_chunks(tenant_a, active_only=False) if chunk.document_status == "superseded"]

    assert replaced.status == "replaced"
    assert len(active) == 10
    assert len(inactive) == 10
    assert all(chunk.document_id == replaced.document_id for chunk in active)
    assert {chunk.document_id for chunk in inactive}.isdisjoint({chunk.document_id for chunk in active})
    assert any("present" in chunk.text and "E002" in chunk.text for chunk in active)

    copy.write_text(original, encoding="utf-8")
    restored = ingest_file(store, copy, tenant_a, root=ROOT)
    assert restored.status == "restored"
    assert store.count_chunks(tenant_a) == 10
    assert store.count_chunks(tenant_a, active_only=False) == 20


def test_needs_review_row_is_stored_and_blank_text_is_skipped() -> None:
    store = MetadataStore()
    tenant_a = context()
    store.save_document(
        tenant_a,
        source_file="review.csv",
        checksum="review-checksum",
        records=[_record(review_status="needs_review"), _blank_record()],
    )
    chunks = store.list_chunks(tenant_a)

    assert store.count_records(tenant_a) == 2
    assert len(chunks) == 1
    assert chunks[0].review_status == "needs_review"
    assert chunks[0].employee_id == "E009"


def test_finance_email_is_not_copied_into_the_chunk() -> None:
    store = MetadataStore()
    ingest_file(store, FINANCE, context(entity_id="ENT-FIN"), root=ROOT)
    chunks = store.list_chunks(context(entity_id="ENT-FIN"))

    assert chunks
    assert all(RAW_EMAIL not in chunk.text for chunk in chunks)
    assert all("@" not in chunk.text for chunk in chunks)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("product_id", "other_product"),
        ("tenant_id", "tenant_b"),
        ("module", "payroll"),
        ("entity_id", "ENT-FIN"),
        ("classification", "restricted"),
    ],
)
def test_a_row_that_changes_scope_saves_nothing(tmp_path: Path, monkeypatch, field: str, value: str) -> None:
    store = MetadataStore()
    mismatched = _record().model_copy(update={field: value})

    def bad_parser(_path, _context, source_file=None):
        return [mismatched]

    monkeypatch.setitem(PARSERS, ".csv", bad_parser)
    planted = tmp_path / "bad.csv"
    planted.write_text("date,employee_id\n", encoding="utf-8")
    with pytest.raises(IngestError, match="extracted row tried to change"):
        ingest_file(store, planted, context(), root=ROOT)

    assert store.count_records(context()) == 0
    assert store.count_chunks(context()) == 0


def test_unsupported_file_is_400_and_the_error_hides_the_key_and_email(tmp_path: Path, caplog) -> None:
    store = MetadataStore()
    api = TestClient(
        create_app(
            store=store,
            registry=build_registry(TENANT_A_KEY, TENANT_B_KEY),
            vector_index=VectorIndex(QdrantClient(location=":memory:")),
        )
    )
    with FINANCE.open("rb") as handle:
        saved = api.post(
            "/ingest",
            headers={"X-API-Key": TENANT_A_KEY},
            files={"file": ("tenant_a_finance_week.xlsx", handle, "application/vnd.ms-excel")},
            data=_scope("ENT-FIN"),
        )
    notes = tmp_path / "notes.txt"
    notes.write_text("not attendance", encoding="utf-8")
    caplog.set_level(logging.DEBUG)
    with notes.open("rb") as handle:
        rejected = api.post(
            "/ingest",
            headers={"X-API-Key": TENANT_A_KEY},
            files={"file": ("notes.txt", handle, "text/plain")},
            data=_scope("ENT-ENG"),
        )

    assert saved.status_code == 200, saved.text
    assert rejected.status_code == 400
    assert "unsupported file type" in rejected.text
    assert TENANT_A_KEY not in rejected.text
    assert TENANT_B_KEY not in rejected.text
    assert RAW_EMAIL not in rejected.text
    assert TENANT_A_KEY not in caplog.text
    assert RAW_EMAIL not in caplog.text
    assert store.count_chunks(context(entity_id="ENT-FIN")) > 0
    assert all("notes.txt" not in chunk.source_file for chunk in store.list_chunks(context(), active_only=False))


def test_an_unexpected_ingest_error_marks_the_job_failed(monkeypatch) -> None:
    store = MetadataStore()
    api = TestClient(
        create_app(
            store=store,
            registry=build_registry(TENANT_A_KEY, TENANT_B_KEY),
            vector_index=VectorIndex(QdrantClient(location=":memory:")),
        ),
        raise_server_exceptions=False,
    )

    def explode(*_args, **_kwargs):
        raise RuntimeError(f"database row included {RAW_EMAIL}")

    monkeypatch.setattr("app.api.routes.ingest.ingest_file", explode)
    with ENGINEERING.open("rb") as handle:
        response = api.post(
            "/ingest",
            headers={"X-API-Key": TENANT_A_KEY},
            files={"file": ("tenant_a_engineering_week.csv", handle, "text/csv")},
            data=_scope("ENT-ENG"),
        )
    job = store.get_job(context(), _only_job(store))

    assert response.status_code == 500
    assert TENANT_A_KEY not in response.text
    assert RAW_EMAIL not in response.text
    assert job is not None
    assert job.status == "failed"
    assert job.error_text == "ingest failed"
    assert RAW_EMAIL not in (job.error_text or "")
    assert store.count_records(context()) == 0


def _only_job(store: MetadataStore) -> str:
    from sqlalchemy import select

    from app.stores.metadata.models import IngestJobRow

    with store._session() as session:
        job_id = session.scalar(select(IngestJobRow.id))
    if job_id is None:
        raise AssertionError("ingest job was not created")
    return job_id


def test_chunk_failure_rolls_back_the_document_and_rows(monkeypatch) -> None:
    store = MetadataStore()

    def explode(*_args, **_kwargs):
        raise RuntimeError("chunk write failed")

    monkeypatch.setattr("app.ingestion.chunks.attach_chunks", explode)
    with pytest.raises(RuntimeError, match="chunk write failed"):
        store.save_document(
            context(),
            source_file="engineering.csv",
            checksum="explode",
            records=[_record()],
        )

    assert store.count_records(context(), active_only=False) == 0
    assert store.count_chunks(context(), active_only=False) == 0


@pytest.mark.parametrize("scope", [{"entity_id": "ENT-FIN"}, {"classification": "restricted"}])
def test_checksum_conflicts_do_not_reuse_a_document_from_another_scope(scope) -> None:
    store = MetadataStore()
    original = ingest_file(store, ENGINEERING, context())
    with pytest.raises(IngestConflict, match="conflicts with retained source evidence"):
        ingest_file(store, ENGINEERING, context(**scope))
    assert store.count_chunks(context(), active_only=False) == original.record_count
    assert {chunk.document_id for chunk in store.list_chunks(context())} == {original.document_id}


def test_same_filename_replacement_is_isolated_by_entity(tmp_path: Path) -> None:
    path = tmp_path / "shared.csv"
    original = ENGINEERING.read_text(encoding="utf-8")
    store = MetadataStore()
    path.write_text(original, encoding="utf-8")
    engineering = ingest_file(store, path, context())
    path.write_text(original.replace("Engineering", "Finance"), encoding="utf-8")
    finance = ingest_file(store, path, context(entity_id="ENT-FIN"))
    path.write_text(original.replace("Engineering", "Finance Update"), encoding="utf-8")
    updated = ingest_file(store, path, context(entity_id="ENT-FIN"))
    assert (finance.version, updated.version) == (1, 2)
    assert {chunk.document_id for chunk in store.list_chunks(context())} == {engineering.document_id, updated.document_id}


def test_restore_under_another_filename_cannot_change_existing_citations(tmp_path: Path) -> None:
    path = tmp_path / "engineering.csv"
    alias = tmp_path / "alias.csv"
    original = ENGINEERING.read_bytes()
    path.write_bytes(original)
    alias.write_bytes(original)
    store = MetadataStore()
    ingest_file(store, path, context())
    path.write_bytes(original.replace(b"Engineering", b"Engineering Update"))
    updated = ingest_file(store, path, context())
    with pytest.raises(IngestConflict):
        ingest_file(store, alias, context())
    assert {chunk.document_id for chunk in store.list_chunks(context())} == {updated.document_id}


def test_empty_or_invalid_encoding_upload_preserves_active_version(tmp_path: Path) -> None:
    path = tmp_path / "engineering.csv"
    path.write_bytes(ENGINEERING.read_bytes())
    store = MetadataStore()
    first = ingest_file(store, path, context())
    for content in (ENGINEERING.read_bytes().splitlines()[0] + b"\n", b"\xff"):
        path.write_bytes(content)
        with pytest.raises(IngestError):
            ingest_file(store, path, context())
        assert {chunk.document_id for chunk in store.list_chunks(context())} == {first.document_id}


@pytest.mark.parametrize("suffix", [".docx", ".xlsx", ".pdf"])
def test_corrupt_supported_container_is_rejected_without_creating_a_document(tmp_path: Path, suffix: str) -> None:
    path = tmp_path / f"corrupt{suffix}"
    path.write_bytes(b"Invalid synthetic container.")
    store = MetadataStore()
    with pytest.raises(IngestError, match="invalid attendance file content"):
        ingest_file(store, path, context())
    assert store.count_records(context(), active_only=False) == 0
    assert store.count_chunks(context(), active_only=False) == 0


def test_overlong_row_is_rejected_before_backend_can_truncate_or_fail() -> None:
    store = MetadataStore()
    oversized = _record().model_copy(update={"employee_id": "E" * 51})
    with pytest.raises(IngestError, match="invalid length or character in employee_id"):
        store.save_document(context(), source_file="review.csv", checksum="oversized", records=[oversized])
    assert store.count_records(context(), active_only=False) == 0


def test_concurrent_document_writes_keep_one_active_version(tmp_path: Path) -> None:
    store = MetadataStore(f"sqlite:///{(tmp_path / 'concurrent.db').as_posix()}")
    caller = context()

    def write(checksum: str):
        return store.save_document(caller, source_file="review.csv", checksum=checksum, records=[_record()])

    with ThreadPoolExecutor(max_workers=4) as pool:
        results = list(pool.map(write, ("initial",) * 4))
        assert len({result.id for result in results}) == 1
        assert sorted(result.status for result in results) == ["created", "unchanged", "unchanged", "unchanged"]
        replacements = list(pool.map(write, ("second", "third")))
    assert sorted(result.version for result in replacements) == [2, 3]
    active = max(replacements, key=lambda result: result.version)
    assert [chunk.document_id for chunk in store.list_chunks(caller)] == [active.id]
    assert store.count_chunks(caller, active_only=False) == 3


def test_failed_chunk_insert_restores_previous_active_version(monkeypatch) -> None:
    store = MetadataStore()
    caller = context()
    first = store.save_document(caller, source_file="review.csv", checksum="original", records=[_record()])

    def fail_after_inserting(session, *_args):
        session.flush()
        raise RuntimeError("chunk persistence failed")

    monkeypatch.setattr("app.ingestion.chunks.attach_chunks", fail_after_inserting)
    with pytest.raises(RuntimeError, match="chunk persistence failed"):
        store.save_document(caller, source_file="review.csv", checksum="replacement", records=[_record()])
    assert store.count_records(caller, active_only=False) == 1
    assert [chunk.document_id for chunk in store.list_chunks(caller, active_only=False)] == [first.id]


def test_upload_conflict_is_correlated_without_exposing_previous_source() -> None:
    store = MetadataStore()
    ingest_file(store, ENGINEERING, context())
    with TestClient(create_app(store=store, registry=build_registry(TENANT_A_KEY, TENANT_B_KEY))) as api:
        rejected = api.post(
            "/ingest", headers={"X-API-Key": TENANT_A_KEY}, data=_scope("ENT-FIN"),
            files={"file": ("duplicate.csv", ENGINEERING.read_bytes())},
        )
    assert rejected.status_code == 409
    assert rejected.json()["request_id"] == rejected.headers["X-Request-ID"]
    assert "tenant_a_engineering_week.csv" not in rejected.text
    assert store.get_job(context(entity_id="ENT-FIN"), _only_job(store)).status == "failed"


def test_locked_metadata_returns_retryable_upload_error(tmp_path: Path) -> None:
    database = tmp_path / "locked.db"
    store = MetadataStore(f"sqlite:///{database.as_posix()}", timeout_seconds=0)
    with TestClient(create_app(store=store, registry=build_registry(TENANT_A_KEY, TENANT_B_KEY))) as api:
        lock = sqlite3.connect(database)
        try:
            lock.execute("BEGIN EXCLUSIVE")
            rejected = api.post(
                "/ingest", headers={"X-API-Key": TENANT_A_KEY}, data=_scope("ENT-ENG"),
                files={"file": (ENGINEERING.name, ENGINEERING.read_bytes())},
            )
        finally:
            lock.close()
    assert rejected.status_code == 503
    assert rejected.json() == {
        "detail": "attendance_metadata_unavailable", "request_id": rejected.headers["X-Request-ID"],
    }
    assert store.count_chunks(context()) == 0


@pytest.mark.parametrize(("filename", "entity"), [
    ("docx/tenant_a_people_ops_week.docx", "ENT-HR"),
    ("pdf/tenant_a_facilities_week.pdf", "ENT-FAC"),
])
def test_word_and_pdf_extractors_create_row_chunks_only(filename: str, entity: str) -> None:
    store = MetadataStore()
    caller = context(entity_id=entity)
    result = ingest_file(store, ROOT / "sample_data" / filename, caller, root=ROOT)
    chunks = store.list_chunks(caller)
    assert len(chunks) == result.record_count > 0
    assert all(chunk.record_id is not None and chunk.source_page_or_row for chunk in chunks)


def _scope(entity_id: str) -> dict[str, str]:
    return {
        "product_id": "attendance_intelligence",
        "tenant_id": "tenant_a",
        "entity_id": entity_id,
        "module": "attendance",
        "role": "hr_admin",
        "classification": "internal",
    }


def _record(review_status: str = "accepted") -> AttendanceRecord:
    return AttendanceRecord(
        attendance_date="2026-03-12",
        employee_id="E009",
        employee_name="Lila Fernandes",
        department="Reception",
        entity_id="ENT-ENG",
        status="present",
        check_in="09:00",
        check_out=None,
        total_hours=None,
        source_file="review.csv",
        source_page_or_row="page 1, line 3",
        extraction_confidence=0.42,
        review_status=review_status,  # type: ignore[arg-type]
        product_id="attendance_intelligence",
        tenant_id="tenant_a",
        module="attendance",
        classification="internal",
    )


def _blank_record() -> AttendanceRecord:
    return AttendanceRecord(
        attendance_date=" ",
        employee_id=" ",
        employee_name=" ",
        department=" ",
        entity_id="ENT-ENG",
        status=None,
        check_in=None,
        check_out=None,
        total_hours=None,
        source_file=" ",
        source_page_or_row=" ",
        extraction_confidence=1.0,
        review_status="accepted",
        product_id="attendance_intelligence",
        tenant_id="tenant_a",
        module="attendance",
        classification="internal",
    )


@pytest.mark.parametrize("duration", ["NaN", "Infinity", "-1", "24.01"])
def test_invalid_daily_hours_reject_upload_without_replacing_active_records(tmp_path, duration):
    path = tmp_path / "hours.csv"
    text = ENGINEERING.read_text(encoding="utf-8")
    path.write_text(text, encoding="utf-8")
    store = MetadataStore()
    first = ingest_file(store, path, context(), root=tmp_path)
    path.write_text(text.replace("8.95", duration, 1), encoding="utf-8")
    with pytest.raises(IngestError, match="finite daily duration"):
        ingest_file(store, path, context(), root=tmp_path)
    assert store.count_records(context()) == first.record_count


def test_duplicate_columns_and_truncated_csv_are_rejected(tmp_path):
    path = tmp_path / "ambiguous.csv"
    original = ENGINEERING.read_text(encoding="utf-8")
    for text in (original.replace("total_hours", "status", 1),
                 original.replace(",8.95", "", 1)):
        path.write_text(text, encoding="utf-8")
        store = MetadataStore()
        with pytest.raises(IngestError, match="duplicate attendance column|does not match the header"):
            ingest_file(store, path, context(), root=tmp_path)
        assert store.count_records(context()) == 0


def test_multi_page_pdf_and_multi_table_docx_preserve_source_locations(tmp_path):
    from pypdf import PdfReader, PdfWriter
    from docx import Document

    store = MetadataStore()
    source = ROOT / "sample_data/pdf/tenant_a_facilities_week.pdf"
    pdf = tmp_path / "two-pages.pdf"
    writer = PdfWriter()
    reader = PdfReader(source)
    writer.add_page(reader.pages[0])
    writer.add_page(reader.pages[0])
    with pdf.open("wb") as target:
        writer.write(target)
    result = ingest_file(store, pdf, context(entity_id="ENT-FAC"), root=tmp_path)
    rows = store.list_records(context(entity_id="ENT-FAC"))
    assert result.record_count == len(rows)
    assert {row.source_page_or_row.split(",")[0] for row in rows} == {"page 1", "page 2"}

    path = tmp_path / "two-tables.docx"
    doc = Document()
    for employee in ("E001", "E002"):
        table = doc.add_table(rows=2, cols=5)
        for cell, value in zip(table.rows[0].cells, ("Date","ID","Employee","Department","Status")):
            cell.text = value
        for cell, value in zip(table.rows[1].cells, ("2026-03-12",employee,"Synthetic Employee","People Ops","Present")):
            cell.text = value
    doc.save(path)
    result = ingest_file(store, path, context(entity_id="ENT-HR"), root=tmp_path)
    assert result.record_count == 2
    assert {row.source_page_or_row for row in store.list_records(context(entity_id="ENT-HR"), allowed_entities={"ENT-HR"})} == {
        "page 1, table row 2", "table 2, row 2",
    }
