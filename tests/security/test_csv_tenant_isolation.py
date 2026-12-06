"""CSV ingest keeps each tenant's rows inside that tenant's query."""

import json
from pathlib import Path

from app.domain.models import RequestContext
from app.ingestion.ingest import ingest_file
from app.stores.metadata.store import MetadataStore

ROOT = Path(__file__).resolve().parents[2]
ENGINEERING = ROOT / "sample_data" / "csv" / "tenant_a_engineering_week.csv"
SALES = ROOT / "sample_data" / "csv" / "tenant_b_sales_week.csv"
EXPECTED = ROOT / "sample_data" / "expected" / "canonical_records.json"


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


def test_engineering_csv_matches_expected_and_second_upload_does_not_duplicate() -> None:
    store = MetadataStore()
    tenant_a = context()
    first = ingest_file(store, ENGINEERING, tenant_a, root=ROOT)
    second = ingest_file(store, ENGINEERING, tenant_a, root=ROOT)

    assert first.status == "created"
    assert first.record_count == 10
    assert second.status == "unchanged"
    assert second.document_id == first.document_id
    assert store.count_records(tenant_a) == 10

    expected = [
        row
        for row in json.loads(EXPECTED.read_text(encoding="utf-8"))["records"]
        if row["source_file"] == "sample_data/csv/tenant_a_engineering_week.csv"
    ]
    stored = store.list_records(tenant_a)
    assert len(stored) == len(expected)
    for got, want in zip(stored, expected, strict=True):
        dumped = got.model_dump()
        for field in (
            "attendance_date",
            "employee_id",
            "employee_name",
            "department",
            "entity_id",
            "status",
            "check_in",
            "check_out",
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
        ):
            assert dumped[field] == want[field]
        assert dumped["total_hours"] == want["total_hours"]


def test_tenant_a_cannot_read_tenant_b_rows() -> None:
    store = MetadataStore()
    ingest_file(store, ENGINEERING, context(), root=ROOT)
    ingest_file(
        store,
        SALES,
        context(tenant_id="tenant_b", entity_id="ENT-SALES"),
        root=ROOT,
    )

    tenant_a_ids = {row.employee_id for row in store.list_records(context())}
    tenant_b_ids = {
        row.employee_id
        for row in store.list_records(context(tenant_id="tenant_b", entity_id="ENT-SALES"))
    }

    assert tenant_a_ids.isdisjoint({"E101", "E102"})
    assert "E001" in tenant_a_ids
    assert tenant_b_ids == {"E101", "E102"}
    assert store.list_records(context(module="payroll")) == []
    assert store.count_records(context()) == 10
    assert store.count_records(context(tenant_id="tenant_b", entity_id="ENT-SALES")) == 10


def test_tenant_column_inside_the_file_is_ignored(tmp_path: Path) -> None:
    planted = tmp_path / "planted.csv"
    planted.write_text(
        "date,employee_id,employee_name,department,status,check_in,check_out,total_hours,tenant_id\n"
        "2026-03-09,E777,Pat Example,Engineering,Present,09:00,17:00,8,tenant_b\n",
        encoding="utf-8",
    )
    store = MetadataStore()
    ingest_file(store, planted, context(), root=ROOT)

    visible_to_a = store.list_records(context())
    visible_to_b = store.list_records(context(tenant_id="tenant_b", entity_id="ENT-SALES"))

    assert [row.employee_id for row in visible_to_a] == ["E777"]
    assert all(row.tenant_id == "tenant_a" for row in visible_to_a)
    assert visible_to_b == []


def test_changed_file_replaces_the_active_version(tmp_path: Path) -> None:
    first_copy = tmp_path / "engineering.csv"
    first_copy.write_text(ENGINEERING.read_text(encoding="utf-8"), encoding="utf-8")
    store = MetadataStore()
    tenant_a = context()
    created = ingest_file(store, first_copy, tenant_a, root=ROOT)

    updated = first_copy.read_text(encoding="utf-8").replace(
        "2026-03-10,E002,Arun Mehta,Engineering,Absent,,,0",
        "2026-03-10,E002,Arun Mehta,Engineering,Present,09:00,18:00,9",
    )
    first_copy.write_text(updated, encoding="utf-8")
    replaced = ingest_file(store, first_copy, tenant_a, root=ROOT)

    active = store.list_records(tenant_a)
    changed = next(row for row in active if row.attendance_date == "2026-03-10" and row.employee_id == "E002")

    assert created.status == "created"
    assert replaced.status == "replaced"
    assert replaced.version == 2
    assert store.count_records(tenant_a) == 10
    assert store.count_records(tenant_a, active_only=False) == 20
    assert changed.status == "present"
    assert changed.check_in == "09:00"
