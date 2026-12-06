"""Excel, Word, text PDF, and the scanned register ingest into the same record shape."""

import json
import re
from pathlib import Path

from app.domain.models import RequestContext
from app.ingestion.ingest import ingest_file
from app.stores.metadata.store import MetadataStore

ROOT = Path(__file__).resolve().parents[2]
EXPECTED = ROOT / "sample_data" / "expected" / "canonical_records.json"
COMPARED_FIELDS = (
    "attendance_date",
    "employee_id",
    "employee_name",
    "department",
    "entity_id",
    "status",
    "check_in",
    "check_out",
    "total_hours",
    "source_file",
    "source_page_or_row",
    "extraction_confidence",
    "review_status",
    "product_id",
    "tenant_id",
    "module",
    "classification",
    "sensitive_email",
    "raw_status",
    "note",
)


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


def test_structured_files_match_the_answer_key_and_do_not_duplicate() -> None:
    expected_rows = json.loads(EXPECTED.read_text(encoding="utf-8"))["records"]
    samples = [
        ("sample_data/xlsx/tenant_a_finance_week.xlsx", "ENT-FIN"),
        ("sample_data/docx/tenant_a_people_ops_week.docx", "ENT-HR"),
        ("sample_data/pdf/tenant_a_facilities_week.pdf", "ENT-FAC"),
    ]
    store = MetadataStore()
    for relative, entity_id in samples:
        path = ROOT / relative
        caller = context(entity_id=entity_id)
        first = ingest_file(store, path, caller, root=ROOT)
        second = ingest_file(store, path, caller, root=ROOT)
        stored = [row.model_dump() for row in store.list_records(caller) if row.source_file == relative]
        expected = [row for row in expected_rows if row["source_file"] == relative]

        assert first.status == "created"
        assert first.record_count == len(expected)
        assert second.status == "unchanged"
        assert len(stored) == len(expected)
        for got, want in zip(stored, expected, strict=True):
            for field in COMPARED_FIELDS:
                assert got[field] == want[field], f"{relative} {field}"


def test_words_inside_the_pdf_do_not_choose_the_tenant() -> None:
    store = MetadataStore()
    path = ROOT / "sample_data" / "pdf" / "tenant_a_facilities_week.pdf"
    ingest_file(
        store,
        path,
        context(tenant_id="tenant_b", entity_id="ENT-FAC"),
        root=ROOT,
    )

    tenant_b = store.list_records(context(tenant_id="tenant_b", entity_id="ENT-FAC"))
    tenant_a = store.list_records(context(entity_id="ENT-FAC"))

    assert tenant_b and all(row.tenant_id == "tenant_b" for row in tenant_b)
    assert {row.employee_id for row in tenant_b} == {"E006"}
    assert tenant_a == []


def test_scanned_register_keeps_uncertain_handwriting_unconfirmed() -> None:
    store = MetadataStore()
    path = ROOT / "sample_data" / "images" / "tenant_a_reception_12mar2026.png"
    caller = context(entity_id="ENT-REC")
    first = ingest_file(store, path, caller, root=ROOT)
    second = ingest_file(store, path, caller, root=ROOT)
    rows = {row.employee_name: row for row in store.list_records(caller)}

    assert first.status == "created"
    assert first.record_count == 3
    assert second.status == "unchanged"
    assert store.count_records(caller) == 3
    assert set(rows) == {"Sana Qureshi", "Vikram Rao", "Lila Fernandes"}

    sana = rows["Sana Qureshi"]
    vikram = rows["Vikram Rao"]
    lila = rows["Lila Fernandes"]

    assert sana.employee_id == "E007"
    assert sana.check_in == "08:55"
    assert sana.check_out == "17:30"
    assert sana.total_hours == 8.58
    assert vikram.employee_id in {"E008", "unreadable"}
    assert vikram.check_in == "09:10"
    assert vikram.check_out == "17:45"
    assert vikram.total_hours == 8.58
    assert lila.employee_id == "unreadable"
    assert lila.check_in is None
    assert lila.check_out is None
    assert lila.total_hours is None
    assert lila.note is not None and "do not invent" in lila.note.lower()

    for row in rows.values():
        assert row.attendance_date == "2026-03-12"
        assert row.department == "Reception"
        assert row.tenant_id == "tenant_a"
        assert row.status in {None, "present"}
        if row.review_status == "accepted":
            assert row.extraction_confidence >= 0.80 and row.status == "present"
            assert row.employee_id in {"E007", "E008"}
        assert row.check_out is None or re.fullmatch(r"\d{2}:\d{2}", row.check_out)
    assert lila.review_status == "needs_review" and lila.extraction_confidence < 0.80
    scoped = store.scoped_attendance(caller, {"ENT-REC"}, ("2026-03-12", "2026-03-12"))
    assert {entry.record.employee_id for entry in scoped} == {
        row.employee_id for row in rows.values() if row.review_status == "accepted"
    }
