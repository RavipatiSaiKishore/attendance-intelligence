"""Build citation-backed entries from already authorized records and chunks."""

import math
import re
from collections.abc import Collection
from dataclasses import replace
from datetime import date

from app.retrieval.contracts import Citation, EvidenceEntry, RetrievalSource
from app.stores.metadata.store import ScopedAttendance, StoredChunk

_ISO_DATE = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}")


def valid_day(value: str) -> bool:
    if not _ISO_DATE.fullmatch(value):
        return False
    try:
        date.fromisoformat(value)
    except ValueError:
        return False
    return True


def chunk_citation(chunk: StoredChunk) -> Citation:
    parts = chunk.text.split(maxsplit=1)
    first = chunk.attendance_date or (parts[0] if parts else "")
    day = first if valid_day(first) else None
    return Citation(
        source_file=chunk.source_file,
        source_page_or_row=chunk.source_page_or_row,
        employee_id=chunk.employee_id or "",
        attendance_date=day or "",
    ).with_source(chunk.document_id, chunk.document_version, record_id=chunk.record_id, chunk_id=chunk.id)


def pack_evidence(
    rows: tuple[ScopedAttendance, ...], chunks: tuple[StoredChunk, ...],
    provenance: dict[str, tuple[RetrievalSource, ...]] | None = None,
    *,
    clock_fields: Collection[str] = (),
) -> tuple[EvidenceEntry, ...]:
    entries: list[EvidenceEntry] = []
    by_record: dict[tuple, int] = {}
    provenance = provenance or {}
    for entry in rows:
        record = entry.record
        key = (entry.document_id, entry.document_version, entry.record_id)
        by_record[key] = len(entries)
        entries.append(EvidenceEntry(
            citation_id=str(len(entries) + 1),
            document_id=entry.document_id,
            document_version=entry.document_version,
            record_id=entry.record_id,
            chunk_id=None,
            source_file=record.source_file,
            source_page_or_row=record.source_page_or_row,
            employee_id=record.employee_id,
            attendance_date=record.attendance_date,
            status=record.status,
            department=record.department,
            check_in=record.check_in if "check_in" in clock_fields else None,
            check_out=record.check_out if "check_out" in clock_fields else None,
            total_hours=(
                record.total_hours if "total_hours" in clock_fields and record.total_hours is not None
                and math.isfinite(record.total_hours) else None
            ),
            entity_id=record.entity_id,
            employee_name=record.employee_name,
            retrieval_sources=("structured",),
        ))
    for chunk in chunks:
        citation = chunk_citation(chunk)
        key = (chunk.document_id, chunk.document_version, chunk.record_id)
        sources = provenance.get(chunk.id, ())
        position = by_record.get(key) if chunk.record_id is not None else None
        if position is not None:
            entry = entries[position]
            entries[position] = replace(
                entry, chunk_id=chunk.id, retrieval_sources=tuple(dict.fromkeys((*entry.retrieval_sources, *sources))),
            )
            continue
        entries.append(EvidenceEntry(
            citation_id=str(len(entries) + 1),
            document_id=chunk.document_id,
            document_version=chunk.document_version,
            record_id=chunk.record_id,
            chunk_id=chunk.id,
            source_file=citation.source_file,
            source_page_or_row=citation.source_page_or_row,
            employee_id=citation.employee_id or None,
            attendance_date=citation.attendance_date or None,
            status=chunk.attendance_status,
            department=chunk.department,
            check_in=chunk.check_in if "check_in" in clock_fields else None,
            check_out=chunk.check_out if "check_out" in clock_fields else None,
            total_hours=(
                chunk.total_hours if "total_hours" in clock_fields and chunk.total_hours is not None
                and math.isfinite(chunk.total_hours) else None
            ),
            entity_id=chunk.entity_id,
            employee_name=chunk.employee_name,
            retrieval_sources=sources,
        ))
    return tuple(entries)



def record_citation(entry: ScopedAttendance) -> Citation:
    record = entry.record
    return Citation(
        source_file=record.source_file,
        source_page_or_row=record.source_page_or_row,
        employee_id=record.employee_id,
        attendance_date=record.attendance_date,
    ).with_source(entry.document_id, entry.document_version, record_id=entry.record_id)


def citation_key(citation: Citation) -> tuple:
    return (
        citation.source_identity, citation.source_file, citation.source_page_or_row,
        citation.employee_id, citation.attendance_date,
    )


def unique_citations(citations: list[Citation]) -> list[Citation]:
    unique: dict[tuple, Citation] = {}
    for item in citations:
        unique.setdefault(citation_key(item), item)
    return list(unique.values())
