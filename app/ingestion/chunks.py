"""Build one evidence chunk for each accepted attendance row.

Word and PDF extractors return rows only. They do not return the intro
paragraph, so this step does not invent a second parser or an extra chunk.
"""

from __future__ import annotations

import uuid

from sqlalchemy.orm import Session

from app.domain.models import AttendanceRecord, RequestContext
from app.ingestion.errors import IngestError
from app.retrieval.packing import redact_text
from app.stores.metadata.models import AttendanceRecordRow, ChunkRow


def evidence_text(record: AttendanceRecord) -> str | None:
    """Canonical line. The finance email is not included."""

    status = record.status or ""
    parts = [
        record.attendance_date.strip(),
        record.employee_id.strip(),
        record.employee_name.strip(),
        record.department.strip(),
        status.strip(),
        record.source_file.strip(),
        record.source_page_or_row.strip(),
    ]
    text = " ".join(redact_text(" ".join(part for part in parts if part)).split())
    return text or None


def attach_chunks(
    session: Session,
    document_id: str,
    rows: list[AttendanceRecordRow],
    records: list[AttendanceRecord],
    context: RequestContext,
) -> None:
    """Insert chunks for this document. Blank lines are skipped. The caller owns the transaction."""

    session.flush()
    chunks: list[ChunkRow] = []
    for row, record in zip(rows, records, strict=True):
        text = evidence_text(record)
        if text is None:
            continue
        if len(text) > 2000:
            raise IngestError(
                "attendance evidence exceeds the chunk text limit",
                source_file=record.source_file, source_page_or_row=record.source_page_or_row,
            )
        chunks.append(
            ChunkRow(
                id=str(uuid.uuid4()),
                document_id=document_id,
                record_id=row.id,
                text=text,
                employee_id=record.employee_id.strip() or None,
                employee_name=record.employee_name.strip() or None,
                source_file=record.source_file,
                source_page_or_row=record.source_page_or_row,
                extraction_confidence=record.extraction_confidence,
                review_status=record.review_status,
                product_id=context.product_id,
                tenant_id=context.tenant_id,
                entity_id=context.entity_id,
                module=context.module,
                classification=context.classification,
            )
        )
    session.add_all(chunks)
