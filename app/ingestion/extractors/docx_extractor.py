"""Word attendance extractor. Attendance tables are extracted; narrative text is treated as data."""

from __future__ import annotations

from pathlib import Path

from docx import Document

from app.domain.models import AttendanceRecord, RequestContext
from app.ingestion.errors import IngestError
from app.ingestion.fields import as_iso_date, build_record, require_text
from app.ingestion.limits import MAX_RECORDS_PER_FILE, MAX_SHEET_COLUMNS

HEADER_MAP = {
    "date": "date",
    "employee": "employee_name",
    "id": "employee_id",
    "department": "department",
    "status": "status",
    "in": "check_in",
    "out": "check_out",
    "hours": "total_hours",
}
REQUIRED = ("date", "employee_id", "employee_name", "department", "status")


def parse_attendance_docx(
    path: Path,
    context: RequestContext,
    *,
    source_file: str | None = None,
) -> list[AttendanceRecord]:
    label = source_file or path.as_posix()
    document = Document(path)
    records: list[AttendanceRecord] = []
    for table_number, table in enumerate(document.tables, start=1):
        if not table.rows:
            continue
        header = [_cell_text(cell) for cell in table.rows[0].cells]
        mapped = [HEADER_MAP.get(name.lower()) for name in header]
        columns = {name: index for index, name in enumerate(mapped) if name is not None}
        if not {"date", "employee_id"} <= set(columns):
            continue
        table_label = "page 1, table row" if table_number == 1 else f"table {table_number}, row"
        if len(header) > MAX_SHEET_COLUMNS or len(table.rows) > MAX_RECORDS_PER_FILE + 1:
            raise IngestError("attendance table exceeds the row or column limit", source_file=label)
        if len(columns) != sum(name is not None for name in mapped):
            raise IngestError("duplicate attendance column", source_file=label, source_page_or_row=f"{table_label} 1")
        missing = [column for column in REQUIRED if column not in columns]
        if missing:
            raise IngestError(
                f"missing columns: {', '.join(missing)}",
                source_file=label,
                source_page_or_row=f"{table_label} 1",
            )
        for offset, row in enumerate(table.rows[1:], start=2):
            cells = [_cell_text(cell) for cell in row.cells]
            if not any(cells):
                continue
            if len(records) >= MAX_RECORDS_PER_FILE:
                raise IngestError("attendance file exceeds the record limit", source_file=label)
            location = f"{table_label} {offset}"
            values = {name: cells[index] if index < len(cells) else "" for name, index in columns.items()}
            records.append(
                build_record(
                    context=context,
                    source_file=label,
                    location=location,
                    attendance_date=as_iso_date(values.get("date"), label, location),
                    employee_id=require_text(values.get("employee_id"), "employee_id", label, location),
                    employee_name=require_text(values.get("employee_name"), "employee_name", label, location),
                    department=require_text(values.get("department"), "department", label, location),
                    raw_status=require_text(values.get("status"), "status", label, location),
                    check_in=values.get("check_in"),
                    check_out=values.get("check_out"),
                    total_hours=values.get("total_hours"),
                )
            )
    if not records:
        raise IngestError("document has no attendance table with records", source_file=label)
    return records


def _cell_text(cell) -> str:
    return cell.text.strip()
