"""Text PDF attendance extractor.

Instructions in the prose, such as which tenant to use, are ignored.
A PDF with no extractable text is rejected here and has to go through the scan reader.
"""

from __future__ import annotations

import re
from pathlib import Path

from pypdf import PdfReader

from app.domain.models import AttendanceRecord, RequestContext
from app.ingestion.errors import IngestError
from app.ingestion.fields import STATUS_MAP, TIME_TEXT, as_iso_date, build_record
from app.ingestion.limits import MAX_PDF_PAGES, MAX_RECORDS_PER_FILE

DATE_TEXT = re.compile(r"^\d{2}/\d{2}/\d{4}$|^\d{4}-\d{2}-\d{2}$")
NUMBER_TEXT = re.compile(r"^\d+(?:\.\d+)?$")


def parse_attendance_pdf(
    path: Path,
    context: RequestContext,
    *,
    source_file: str | None = None,
) -> list[AttendanceRecord]:
    label = source_file or path.as_posix()
    reader = PdfReader(path)
    if reader.is_encrypted:
        raise IngestError("encrypted pdf is unsupported", source_file=label)
    if not reader.pages:
        raise IngestError("pdf has no pages", source_file=label)
    if len(reader.pages) > MAX_PDF_PAGES:
        raise IngestError("attendance PDF exceeds the page limit", source_file=label)
    records: list[AttendanceRecord] = []
    for page_number, page in enumerate(reader.pages, start=1):
        text = page.extract_text() or ""
        if not text.strip():
            raise IngestError("pdf page has no text layer; ingest it as a scanned image",
                              source_file=label, source_page_or_row=f"page {page_number}")
        table_row = 1
        for line in text.splitlines():
            parsed = _parse_line(line.strip())
            if parsed is None:
                parts = line.split()
                if len(parts) >= 2 and DATE_TEXT.fullmatch(parts[0]) and re.fullmatch(r"E\d+", parts[1]):
                    raise IngestError("attendance row could not be parsed", source_file=label,
                                      source_page_or_row=f"page {page_number}, table row {table_row + 1}")
                continue
            table_row += 1
            if len(records) >= MAX_RECORDS_PER_FILE:
                raise IngestError("attendance file exceeds the record limit", source_file=label)
            location = f"page {page_number}, table row {table_row}"
            records.append(
                build_record(
                    context=context,
                    source_file=label,
                    location=location,
                    attendance_date=as_iso_date(parsed["date"], label, location),
                    employee_id=parsed["employee_id"],
                    employee_name=parsed["employee_name"],
                    department=parsed["department"],
                    raw_status=parsed["status"],
                    check_in=parsed["check_in"],
                    check_out=parsed["check_out"],
                    total_hours=parsed["total_hours"],
                )
            )
    if not records:
        raise IngestError("pdf text did not contain an attendance table", source_file=label)
    return records


def _parse_line(line: str) -> dict[str, str | None] | None:
    parts = line.split()
    if len(parts) < 6 or not DATE_TEXT.fullmatch(parts[0]) or not re.fullmatch(r"E\d+", parts[1]):
        return None
    if not NUMBER_TEXT.fullmatch(parts[-1]):
        return None
    cursor = len(parts) - 2
    check_in = check_out = None
    if TIME_TEXT.fullmatch(parts[cursor]) and TIME_TEXT.fullmatch(parts[cursor - 1]):
        check_out = parts[cursor]
        check_in = parts[cursor - 1]
        cursor -= 2
    status = parts[cursor]
    if status.lower() not in STATUS_MAP and cursor > 3:
        status = f"{parts[cursor - 1]} {parts[cursor]}"
        cursor -= 1
    if status.lower() not in STATUS_MAP:
        return None
    department = parts[cursor - 1]
    name = " ".join(parts[2 : cursor - 1])
    if not name:
        return None
    return {
        "date": parts[0],
        "employee_id": parts[1],
        "employee_name": name,
        "department": department,
        "status": status,
        "check_in": check_in,
        "check_out": check_out,
        "total_hours": parts[-1],
    }
