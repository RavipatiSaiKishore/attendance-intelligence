"""Export returns the same permitted rows in JSON, Excel, and PDF."""

from io import BytesIO
import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from openpyxl import load_workbook
from pypdf import PdfReader

from app.auth.keys import build_registry
from app.domain.models import RequestContext
from app.export.pdf import RECORD_ATTACHMENT
from app.export.records import EXPORT_FIELDS
from app.ingestion.ingest import ingest_file
from app.main import create_app
from app.stores.metadata.store import MetadataStore

ROOT = Path(__file__).resolve().parents[2]
TENANT_A_KEY = "export-test-tenant-a"
TENANT_B_KEY = "export-test-tenant-b"
RAW_EMAIL = "kavya.iyer@northwind.example"


def client() -> tuple[TestClient, MetadataStore]:
    store = MetadataStore("sqlite:///:memory:")
    app = create_app(store=store, registry=build_registry(TENANT_A_KEY, TENANT_B_KEY))
    return TestClient(app), store


def context(tenant_id: str, entity_id: str) -> RequestContext:
    return RequestContext(
        product_id="attendance_intelligence",
        tenant_id=tenant_id,
        entity_id=entity_id,
        module="attendance",
        role="hr_admin",
        classification="internal",
    )


def load(store: MetadataStore) -> None:
    files = [
        ("sample_data/csv/tenant_a_engineering_week.csv", "tenant_a", "ENT-ENG"),
        ("sample_data/xlsx/tenant_a_finance_week.xlsx", "tenant_a", "ENT-FIN"),
        ("sample_data/csv/tenant_b_sales_week.csv", "tenant_b", "ENT-SALES"),
    ]
    for relative, tenant_id, entity_id in files:
        ingest_file(store, ROOT / relative, context(tenant_id, entity_id), root=ROOT)


def body(export_format: str, tenant_id: str = "tenant_a", entity_id: str = "ENT-ENG", filters: dict | None = None) -> dict:
    payload = {
        "format": export_format,
        "product_id": "attendance_intelligence",
        "tenant_id": tenant_id,
        "entity_id": entity_id,
        "module": "attendance",
        "role": "hr_admin",
        "classification": "internal",
    }
    if filters is not None:
        payload["filters"] = filters
    return payload


def test_three_formats_match_and_hide_the_other_tenant() -> None:
    api, store = client()
    load(store)
    headers = {"X-API-Key": TENANT_A_KEY}

    json_response = api.post("/export", headers=headers, json=body("json"))
    xlsx_response = api.post("/export", headers=headers, json=body("xlsx"))
    pdf_response = api.post("/export", headers=headers, json=body("pdf"))

    assert json_response.status_code == 200, json_response.text
    assert xlsx_response.status_code == 200
    assert pdf_response.status_code == 200
    payload = json_response.json()
    excel_rows = _xlsx_rows(xlsx_response.content)
    pdf_rows = _pdf_rows(pdf_response.content)

    assert payload["tenant_id"] == "tenant_a"
    assert payload["role"] == "hr_admin"
    assert payload["record_count"] == len(payload["records"]) == len(excel_rows) == len(pdf_rows)
    assert payload["records"] == excel_rows == pdf_rows
    assert {row["employee_id"] for row in payload["records"]} >= {"E002", "E003"}
    assert all(not row["employee_id"].startswith("E10") for row in payload["records"])
    assert all(row["source_file"] and row["source_page_or_row"] for row in payload["records"])
    assert RAW_EMAIL not in json_response.text
    assert RAW_EMAIL.encode() not in xlsx_response.content
    assert RAW_EMAIL not in pdf_response.content.decode("latin-1", errors="ignore")
    assert any(row["sensitive_email"] == "***" for row in payload["records"])
    assert TENANT_A_KEY not in json_response.text


def test_tenant_b_export_does_not_include_tenant_a() -> None:
    api, store = client()
    load(store)
    response = api.post(
        "/export",
        headers={"X-API-Key": TENANT_B_KEY},
        json=body("json", "tenant_b", "ENT-SALES"),
    )

    assert response.status_code == 200, response.text
    records = response.json()["records"]
    assert records
    assert {row["employee_id"] for row in records} <= {"E101", "E102"}
    assert "E002" not in response.text
    assert RAW_EMAIL not in response.text


def test_denied_export_does_not_read_rows(monkeypatch) -> None:
    api, store = client()
    load(store)

    def fail_if_called(*_args, **_kwargs):
        raise AssertionError("list_records must not run")

    monkeypatch.setattr(store, "list_records", fail_if_called)
    missing = api.post("/export", json=body("json"))
    unknown = api.post("/export", headers={"X-API-Key": "not-a-known-demo-key"}, json=body("json"))
    cross_tenant = api.post(
        "/export",
        headers={"X-API-Key": TENANT_A_KEY},
        json=body("json", "tenant_b", "ENT-SALES"),
    )
    other_entity = api.post(
        "/export",
        headers={"X-API-Key": TENANT_A_KEY},
        json=body("json", filters={"entity_id": "ENT-SALES"}),
    )

    assert missing.status_code == 401
    assert missing.json()["detail"] == "missing_key"
    assert unknown.status_code == 401
    assert unknown.json()["detail"] == "unknown_key"
    assert cross_tenant.status_code == 403
    assert cross_tenant.json()["detail"] == "tenant_mismatch"
    assert other_entity.status_code == 403
    assert other_entity.json()["detail"] == "entity_not_allowed"
    assert TENANT_A_KEY not in cross_tenant.text


def test_entity_filter_limits_every_format() -> None:
    api, store = client()
    load(store)
    headers = {"X-API-Key": TENANT_A_KEY}
    filters = {"entity_id": "ENT-ENG"}
    exported = [
        api.post("/export", headers=headers, json=body(export_format, filters=filters))
        for export_format in ("json", "xlsx", "pdf")
    ]
    json_rows = exported[0].json()["records"]
    xlsx_rows = _xlsx_rows(exported[1].content)
    pdf_rows = _pdf_rows(exported[2].content)

    assert exported[0].status_code == 200
    assert json_rows == xlsx_rows == pdf_rows
    assert json_rows
    assert {row["entity_id"] for row in json_rows} == {"ENT-ENG"}


@pytest.mark.parametrize("fmt", ["json", "xlsx", "pdf"])
def test_blank_filter_never_broadens_export(fmt):
    api, store = client()
    load(store)
    headers = {"X-API-Key": TENANT_A_KEY}
    for key, expected in (("date", 400), ("entity_id", 403)):
        response = api.post("/export", headers=headers, json=body(fmt, filters={key: "  "}))
        assert response.status_code == expected
        assert "records" not in response.json()


def test_long_unicode_and_formula_like_values_survive_export_safely() -> None:
    api, store = client()
    load(store)
    caller = context("tenant_a", "ENT-ENG")
    original = next(row for row in store.list_records(caller) if row.entity_id == caller.entity_id)
    source = "Réception-" + "long-reference-" * 15 + "東京.csv"
    name = "=1+1"
    record = original.model_copy(update={
        "source_file": source, "employee_name": name, "note": "Synthetic contact: contact@example.invalid",
    })
    store.save_document(caller, source_file=source, checksum="long-source-export", records=[record])
    headers = {"X-API-Key": TENANT_A_KEY}
    reports = {fmt: api.post("/export", headers=headers, json=body(fmt)) for fmt in ("json", "xlsx", "pdf")}
    assert all(response.status_code == 200 for response in reports.values())
    expected = reports["json"].json()["records"]
    long_record = next(row for row in expected if row["source_file"] == source)
    assert long_record["note"] == "Synthetic contact: [redacted]"
    assert _xlsx_rows(reports["xlsx"].content) == expected
    sheet = load_workbook(BytesIO(reports["xlsx"].content)).active
    assert any(cell.value == name and cell.data_type == "s" for cell in sheet["C"])
    pdf = PdfReader(BytesIO(reports["pdf"].content))
    assert len(pdf.pages) > 1
    assert json.loads(pdf.attachments[RECORD_ATTACHMENT][0]) == expected
    visible = "\n".join(page.extract_text() or "" for page in pdf.pages)
    assert "source_file: Réception-" in visible and r"\u6771\u4eac.csv" in visible


def test_export_materializes_only_rows_inside_the_sql_scope(monkeypatch) -> None:
    api, store = client()
    load(store)
    convert = store._to_record
    seen = []

    def capture(row):
        seen.append((row.tenant_id, row.entity_id, row.attendance_date))
        return convert(row)

    monkeypatch.setattr(store, "_to_record", capture)
    response = api.post("/export", headers={"X-API-Key": TENANT_A_KEY}, json=body("json", filters={
        "entity_id": "ENT-FIN", "date": "2026-03-12",
    }))
    assert response.status_code == 200 and response.json()["entity_id"] == "ENT-FIN"
    assert seen and set(seen) == {("tenant_a", "ENT-FIN", "2026-03-12")}


def _xlsx_rows(content: bytes) -> list[dict[str, object]]:
    sheet = load_workbook(BytesIO(content)).active
    header_index = next(index for index, row in enumerate(sheet.iter_rows(values_only=True), start=1) if row[0] == EXPORT_FIELDS[0])
    rows = []
    for values in sheet.iter_rows(min_row=header_index + 1, values_only=True):
        if values[0] is None:
            continue
        row = {}
        for name, value in zip(EXPORT_FIELDS, values, strict=True):
            if name == "total_hours" and value is not None:
                value = round(float(value), 2)
            if name == "extraction_confidence" and value is not None:
                value = float(value)
            row[name] = value
        rows.append(row)
    return rows


def _pdf_rows(content: bytes) -> list[dict[str, object]]:
    text = "\n".join(page.extract_text() or "" for page in PdfReader(BytesIO(content)).pages)
    rows = []
    for block in text.split("---"):
        values = {}
        for line in block.splitlines():
            if ": " not in line:
                continue
            name, raw = line.split(": ", 1)
            if name in EXPORT_FIELDS:
                values[name] = _pdf_value(name, raw.strip())
        if "employee_id" in values:
            rows.append({name: values.get(name) for name in EXPORT_FIELDS})
    return rows


def _pdf_value(name: str, raw: str) -> object:
    if raw == "":
        return None
    if name == "total_hours":
        return round(float(raw), 2)
    if name == "extraction_confidence":
        return float(raw)
    return raw
