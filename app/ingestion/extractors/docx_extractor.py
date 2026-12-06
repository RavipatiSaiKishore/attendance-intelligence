"""Word attendance extractor. Only the first table is read. Narrative text is not trusted."""

from __future__ import annotations

from pathlib import Path

from docx import Document

from app.domain.models import AttendanceRecord, RequestContext
from app.ingestion.errors import IngestError
from app.ingestion.fields import as_iso_date, build_record, require_text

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
    if not document.tables or not document.tables[0].rows:
        raise IngestError("document has no attendance table", source_file=label)
    table = document.tables[0]
    header = [_cell_text(cell) for cell in table.rows[0].cells]
    columns = {HEADER_MAP[name.lower()]: index for index, name in enumerate(header) if name.lower() in HEADER_MAP}
    missing = [column for column in REQUIRED if column not in columns]
    if missing:
        raise IngestError(
            f"missing columns: {', '.join(missing)}",
            source_file=label,
            source_page_or_row="page 1, table row 1",
        )

    records: list[AttendanceRecord] = []
    for offset, row in enumerate(table.rows[1:], start=2):
        cells = [_cell_text(cell) for cell in row.cells]
        if not any(cells):
            continue
        location = f"page 1, table row {offset}"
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
    return records


def _cell_text(cell) -> str:
    return cell.text.strip()
