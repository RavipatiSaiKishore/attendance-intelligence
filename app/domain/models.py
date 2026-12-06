"""Canonical attendance record and the caller context that scopes every read and write."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

RouteName = Literal["structured", "document", "hybrid", "none"]
AttendanceStatus = Literal["present", "absent", "leave", "holiday", "work_from_home"]
ReviewStatus = Literal["accepted", "needs_review"]


class RequestContext(BaseModel):
    """Who is calling. Access checks use this object. The file does not supply it."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    product_id: str = Field(min_length=1)
    tenant_id: str = Field(min_length=1)
    entity_id: str = Field(min_length=1)
    module: str = Field(min_length=1)
    role: str = Field(min_length=1)
    classification: str = Field(min_length=1)


class AttendanceRecord(BaseModel):
    """One normalized attendance row, with the source location and the scope that owns it."""

    model_config = ConfigDict(extra="forbid")

    attendance_date: str
    employee_id: str
    employee_name: str
    department: str
    entity_id: str
    status: AttendanceStatus | None = None
    check_in: str | None
    check_out: str | None
    total_hours: float | None
    source_file: str
    source_page_or_row: str
    extraction_confidence: float
    review_status: ReviewStatus
    product_id: str
    tenant_id: str
    module: str
    classification: str
    sensitive_email: str | None = None
    raw_status: str | None = None
    note: str | None = None
