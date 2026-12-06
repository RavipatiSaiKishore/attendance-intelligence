"""Download permitted attendance rows as JSON, Excel, or PDF."""

from __future__ import annotations

from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, Response
from pydantic import BaseModel, ConfigDict, Field

from app.api.deps import PROTECTED_RESPONSES, AuthorizedCall, require_context
from app.export.pdf import build_pdf
from app.export.records import permitted_rows
from app.export.xlsx import build_xlsx
from app.orchestration.query import normalize_filter_date
from app.stores.metadata.store import MetadataStore

router = APIRouter()

XLSX_MEDIA = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"


class ExportFilters(BaseModel):
    """Optional narrowing. These fields do not grant a tenant or an entity."""

    model_config = ConfigDict(extra="forbid")

    date: str | None = None
    entity_id: str | None = None


class ExportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    format: Literal["json", "xlsx", "pdf"]
    product_id: str = Field(min_length=1)
    tenant_id: str = Field(min_length=1)
    entity_id: str = Field(min_length=1)
    module: str = Field(min_length=1)
    role: str = Field(min_length=1)
    classification: str = Field(min_length=1)
    filters: ExportFilters | None = None


class ExportResponse(BaseModel):
    request_id: str
    tenant_id: str
    entity_id: str
    role: str
    record_count: int
    records: list[dict[str, object]]


EXPORT_JSON_SCHEMA = ExportResponse.model_json_schema()


@router.post(
    "/export",
    response_model=None,
    responses={
        200: {
            "description": "Permitted rows as JSON, or the same rows as an Excel or PDF file.",
            "content": {
                "application/json": {"schema": EXPORT_JSON_SCHEMA},
                XLSX_MEDIA: {"schema": {"type": "string", "format": "binary"}},
                "application/pdf": {"schema": {"type": "string", "format": "binary"}},
            },
        },
        **PROTECTED_RESPONSES,
        400: {"description": "The date filter is not a calendar day."},
        503: {"description": "Attendance metadata is temporarily unavailable."},
    },
)
def export_records(
    request: Request,
    body: ExportRequest,
    authorized: AuthorizedCall = Depends(require_context),
) -> Response:
    on_date, entity_filter = _filters(body, authorized)
    store: MetadataStore = request.app.state.store
    rows = permitted_rows(
        store,
        authorized.context,
        authorized.entity_ids,
        on_date=on_date,
        entity_filter=entity_filter,
    )
    entity_id = entity_filter or authorized.context.entity_id
    if body.format == "json":
        payload = ExportResponse(
            request_id=authorized.request_id,
            tenant_id=authorized.context.tenant_id,
            entity_id=entity_id,
            role=authorized.context.role,
            record_count=len(rows),
            records=rows,
        )
        return JSONResponse(payload.model_dump())
    if body.format == "xlsx":
        content = build_xlsx(
            rows,
            request_id=authorized.request_id,
            tenant_id=authorized.context.tenant_id,
            entity_id=entity_id,
            role=authorized.context.role,
        )
        return Response(
            content=content,
            media_type=XLSX_MEDIA,
            headers={"Content-Disposition": 'attachment; filename="attendance.xlsx"'},
        )
    content = build_pdf(
        rows,
        request_id=authorized.request_id,
        tenant_id=authorized.context.tenant_id,
        entity_id=entity_id,
        role=authorized.context.role,
    )
    return Response(
        content=content,
        media_type="application/pdf",
        headers={"Content-Disposition": 'attachment; filename="attendance.pdf"'},
    )


def _filters(body: ExportRequest, authorized: AuthorizedCall) -> tuple[str | None, str | None]:
    if body.filters is None:
        return None, None
    entity_filter = body.filters.entity_id
    if entity_filter is not None:
        entity_filter = entity_filter.strip()
    raw_date = body.filters.date
    if entity_filter is not None and entity_filter not in authorized.entity_ids:
        raise HTTPException(status_code=403, detail="entity_not_allowed")
    if raw_date is None:
        return None, entity_filter
    on_date = normalize_filter_date(raw_date)
    if on_date is None:
        raise HTTPException(status_code=400, detail="invalid_date")
    return on_date, entity_filter
