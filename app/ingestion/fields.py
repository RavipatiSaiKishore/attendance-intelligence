"""Shared field parsing. Scope still comes from the caller, never from the file."""

from __future__ import annotations

import re
import math
from datetime import date, datetime, time

from app.domain.models import AttendanceRecord, RequestContext
from app.ingestion.errors import IngestError

STATUS_MAP = {
    "present": "present",
    "p": "present",
    "absent": "absent",
    "a": "absent",
    "leave": "leave",
    "l": "leave",
    "on leave": "leave",
    "holiday": "holiday",
    "wfh": "work_from_home",
    "work from home": "work_from_home",
    "work_from_home": "work_from_home",
}

TIME_TEXT = re.compile(r"^(?:[01]\d|2[0-3]):[0-5]\d$")
REVIEW_THRESHOLD = 0.80
EMAIL_NOTE = "Email is synthetic and should be masked for roles that cannot see contact fields."


def blank(value: object) -> str | None:
    if value is None:
        return None
    stripped = str(value).strip()
    return stripped or None


def map_status(raw: str, source_file: str, location: str) -> str:
    status = STATUS_MAP.get(raw.strip().lower())
    if status is None:
        raise IngestError(
            "unsupported status",
            source_file=source_file,
            source_page_or_row=location,
        )
    return status


def parse_hours(value: object, source_file: str, location: str) -> float | None:
    text = blank(value)
    if text is None:
        return None
    try:
        hours = float(text)
    except (ValueError, OverflowError):
        hours = float("nan")
    if not math.isfinite(hours) or not 0 <= hours <= 24:
        raise IngestError(
            "hours must be a finite daily duration between 0 and 24",
            source_file=source_file,
            source_page_or_row=location,
        )
    return round(hours, 2)


def parse_clock(value: object) -> str | None:
    if isinstance(value, time):
        return value.strftime("%H:%M")
    if isinstance(value, datetime):
        return value.strftime("%H:%M")
    text = blank(value)
    if text is None:
        return None
    if TIME_TEXT.fullmatch(text):
        return text
    return text


def as_iso_date(value: object, source_file: str, location: str) -> str:
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    text = blank(value)
    if text is None:
        raise IngestError("date is empty", source_file=source_file, source_page_or_row=location)
    for pattern in ("%Y-%m-%d", "%d/%m/%Y", "%d %B %Y", "%d %b %Y"):
        try:
            return datetime.strptime(text, pattern).date().isoformat()
        except ValueError:
            continue
    raise IngestError(
        "date must be YYYY-MM-DD, DD/MM/YYYY, or D Month YYYY",
        source_file=source_file,
        source_page_or_row=location,
    )


def require_text(value: object, column: str, source_file: str, location: str) -> str:
    text = blank(value)
    if text is None:
        raise IngestError(f"{column} is empty", source_file=source_file, source_page_or_row=location)
    return text


def build_record(
    *,
    context: RequestContext,
    source_file: str,
    location: str,
    attendance_date: str,
    employee_id: str,
    employee_name: str,
    department: str,
    raw_status: str,
    check_in: object,
    check_out: object,
    total_hours: object,
    sensitive_email: str | None = None,
    extraction_confidence: float = 1.0,
    review_status: str = "accepted",
    note: str | None = None,
) -> AttendanceRecord:
    clock_in = parse_clock(check_in)
    clock_out = parse_clock(check_out)
    if clock_in is not None and not TIME_TEXT.fullmatch(clock_in):
        raise IngestError(
            "check-in must be HH:MM",
            source_file=source_file,
            source_page_or_row=location,
        )
    if clock_out is not None and not TIME_TEXT.fullmatch(clock_out):
        raise IngestError(
            "check-out must be HH:MM",
            source_file=source_file,
            source_page_or_row=location,
        )
    return AttendanceRecord(
        attendance_date=attendance_date,
        employee_id=employee_id,
        employee_name=employee_name,
        department=department,
        entity_id=context.entity_id,
        status=map_status(raw_status, source_file, location),  # type: ignore[arg-type]
        check_in=clock_in,
        check_out=clock_out,
        total_hours=parse_hours(total_hours, source_file, location),
        source_file=source_file,
        source_page_or_row=location,
        extraction_confidence=extraction_confidence,
        review_status=review_status,  # type: ignore[arg-type]
        product_id=context.product_id,
        tenant_id=context.tenant_id,
        module=context.module,
        classification=context.classification,
        sensitive_email=sensitive_email,
        raw_status=raw_status,
        note=note if sensitive_email is None else EMAIL_NOTE,
    )
