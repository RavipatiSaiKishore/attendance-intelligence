"""CSV attendance extractor.

Scope fields come from RequestContext. A tenant, product, or role column inside
the file is ignored, so the file cannot claim another tenant.
"""

from __future__ import annotations

import csv
import io
from pathlib import Path

from app.domain.models import AttendanceRecord, RequestContext
from app.ingestion.errors import IngestError
from app.ingestion.fields import as_iso_date, build_record
from app.ingestion.limits import MAX_RECORDS_PER_FILE

REQUIRED_COLUMNS = (
    "date",
    "employee_id",
    "employee_name",
    "department",
    "status",
    "check_in",
    "check_out",
    "total_hours",
)


def parse_attendance_csv(
    path: Path,
    context: RequestContext,
    *,
    source_file: str | None = None,
) -> list[AttendanceRecord]:
    label = source_file or path.as_posix()
    try:
        text = path.read_text(encoding="utf-8-sig")
    except OSError as exc:
        raise IngestError(str(exc), source_file=label) from exc

    reader = csv.DictReader(io.StringIO(text))
    fieldnames = [name.strip().lower() for name in (reader.fieldnames or [])]
    if len(fieldnames) != len(set(fieldnames)):
        raise IngestError("duplicate attendance column", source_file=label, source_page_or_row="row 1")
    missing = [column for column in REQUIRED_COLUMNS if column not in fieldnames]
    if missing:
        raise IngestError(
            f"missing columns: {', '.join(missing)}",
            source_file=label,
            source_page_or_row="row 1",
        )

    records: list[AttendanceRecord] = []
    for row_number, raw in enumerate(reader, start=2):
        if len(records) >= MAX_RECORDS_PER_FILE:
            raise IngestError("attendance file exceeds the record limit", source_file=label)
        if None in raw or any(value is None for value in raw.values()):
            raise IngestError("CSV row does not match the header", source_file=label, source_page_or_row=f"row {row_number}")
        row = {(key or "").strip().lower(): (value or "") for key, value in raw.items()}
        location = f"row {row_number}"
        records.append(
            build_record(
                context=context,
                source_file=label,
                location=location,
                attendance_date=as_iso_date(_require(row, "date", label, location), label, location),
                employee_id=_require(row, "employee_id", label, location),
                employee_name=_require(row, "employee_name", label, location),
                department=_require(row, "department", label, location),
                raw_status=_require(row, "status", label, location),
                check_in=row.get("check_in"),
                check_out=row.get("check_out"),
                total_hours=row.get("total_hours"),
            )
        )
    return records


def _require(row: dict[str, str], column: str, source_file: str, location: str) -> str:
    value = (row.get(column) or "").strip()
    if not value:
        raise IngestError(f"{column} is empty", source_file=source_file, source_page_or_row=location)
    return value
