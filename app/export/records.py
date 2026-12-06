"""Rows a caller may export. Selection happens before any file is built."""

from __future__ import annotations

import math

from app.domain.models import AttendanceRecord, RequestContext
from app.retrieval.packing import redact_text
from app.stores.metadata.store import MetadataStore

EXPORT_FIELDS = (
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
MASKED_EMAIL = "***"


def permitted_rows(
    store: MetadataStore,
    context: RequestContext,
    allowed_entities: frozenset[str],
    *,
    on_date: str | None = None,
    entity_filter: str | None = None,
) -> list[dict[str, object]]:
    entities = allowed_entities if entity_filter is None else allowed_entities & {entity_filter}
    selected = store.list_records(context, allowed_entities=entities, on_date=on_date)
    selected.sort(key=lambda row: (row.attendance_date, row.employee_id, row.source_file, row.source_page_or_row))
    return [_project(row) for row in selected]


def _project(row: AttendanceRecord) -> dict[str, object]:
    hours = None if row.total_hours is None or not math.isfinite(row.total_hours) else round(row.total_hours, 2)
    values: dict[str, object] = {
        "attendance_date": row.attendance_date,
        "employee_id": row.employee_id,
        "employee_name": row.employee_name,
        "department": row.department,
        "entity_id": row.entity_id,
        "status": row.status,
        "check_in": row.check_in,
        "check_out": row.check_out,
        "total_hours": hours,
        "source_file": row.source_file,
        "source_page_or_row": row.source_page_or_row,
        "extraction_confidence": row.extraction_confidence if math.isfinite(row.extraction_confidence) else None,
        "review_status": row.review_status,
        "product_id": row.product_id,
        "tenant_id": row.tenant_id,
        "module": row.module,
        "classification": row.classification,
        "sensitive_email": None if row.sensitive_email is None else MASKED_EMAIL,
        "raw_status": row.raw_status,
        "note": row.note,
    }
    return {
        name: (redact_text(values[name]) or None) if isinstance(values[name], str) else values[name] for name in EXPORT_FIELDS
    }
