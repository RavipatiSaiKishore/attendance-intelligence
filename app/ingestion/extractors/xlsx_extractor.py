"""Excel attendance extractor. The Legend sheet is a code list, not attendance rows."""

from __future__ import annotations

from pathlib import Path

from openpyxl import load_workbook

from app.domain.models import AttendanceRecord, RequestContext
from app.ingestion.errors import IngestError
from app.ingestion.fields import as_iso_date, blank, build_record, require_text

HEADER_MAP = {
    "attendance date": "date",
    "date": "date",
    "emp id": "employee_id",
    "employee id": "employee_id",
    "employee_id": "employee_id",
    "name": "employee_name",
    "employee": "employee_name",
    "employee name": "employee_name",
    "dept": "department",
    "department": "department",
    "attendance status": "status",
    "status": "status",
    "in time": "check_in",
    "in": "check_in",
    "out time": "check_out",
    "out": "check_out",
    "hours": "total_hours",
    "email": "email",
}
REQUIRED = ("date", "employee_id", "employee_name", "department", "status")


def parse_attendance_xlsx(
    path: Path,
    context: RequestContext,
    *,
    source_file: str | None = None,
) -> list[AttendanceRecord]:
    label = source_file or path.as_posix()
    workbook = load_workbook(path, data_only=True)
    if "Attendance" not in workbook.sheetnames:
        raise IngestError("workbook has no Attendance sheet", source_file=label)
    sheet = workbook["Attendance"]
    header_row = next(sheet.iter_rows(min_row=1, max_row=1, values_only=False))
    columns: dict[str, int] = {}
    for cell in header_row:
        name = blank(cell.value)
        if name is None:
            continue
        mapped = HEADER_MAP.get(name.lower())
        if mapped is not None:
            columns[mapped] = cell.column - 1
    missing = [column for column in REQUIRED if column not in columns]
    if missing:
        raise IngestError(
            f"missing columns: {', '.join(missing)}",
            source_file=label,
            source_page_or_row="Attendance!row 1",
        )

    records: list[AttendanceRecord] = []
    for excel_row in sheet.iter_rows(min_row=2):
        row = [cell.value for cell in excel_row]
        if all(blank(value) is None for value in row):
            continue
        location = f"Attendance!row {excel_row[0].row}"
        values = {name: row[index] if index < len(row) else None for name, index in columns.items()}
        email = blank(values.get("email"))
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
                sensitive_email=email,
            )
        )
    return records
