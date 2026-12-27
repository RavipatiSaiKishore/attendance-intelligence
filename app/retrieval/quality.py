"""Deterministic candidate selection and material attendance conflict checks."""

from __future__ import annotations

import math
import re
from collections import defaultdict
from collections.abc import Callable, Collection
from dataclasses import dataclass
from typing import TYPE_CHECKING

from app.domain.models import AttendanceRecord, RequestContext
from app.domain.concepts import FIELD_PATTERNS, normalize_status_phrases
from app.retrieval.confidence import CONFIDENCE
from app.retrieval.contracts import Reason, RetrievalSource
from app.retrieval.evidence import chunk_citation, valid_day
from app.retrieval.packing import approved_label, approved_clock
from app.stores.metadata.store import MetadataStore, ScopedAttendance, StoredChunk

if TYPE_CHECKING:
    from app.retrieval.rewrite import SearchQuestion

_TOKEN = re.compile(r"[^\W_]+")
_EMAIL = re.compile(r"\S+@\S+")
_STATUS = {"present", "absent", "leave", "holiday", "workfromhome"}
_STOP = set("""
    please show give me find provide cite the a an is was were be had has on in for of to through
    and or where record records came from source sources evidence citation citations attendance
    who what which department departments employee employees id as with using supporting about
    during that this average highest lowest count percentage rate work working day days all every each
    january february march april may june july august september october november december
""".split())
_FIELDS = FIELD_PATTERNS


@dataclass(frozen=True)
class Candidate:
    chunk: StoredChunk
    sources: tuple[RetrievalSource, ...]
    vector_rank: int | None = None


@dataclass(frozen=True)
class Selection:
    candidates: tuple[Candidate, ...] = ()
    confidence: float = CONFIDENCE["unavailable"]
    reason: Reason | None = None
    complete: bool = True


def attendance_key(record: AttendanceRecord) -> tuple[str, str, str]:
    return record.entity_id, record.employee_id, record.attendance_date


def group_attendance(
    entries: Collection[ScopedAttendance],
) -> dict[tuple[str, str, str], list[ScopedAttendance]]:
    groups = defaultdict(list)
    for entry in entries:
        if entry.record.employee_id.strip() and valid_day(entry.record.attendance_date):
            groups[attendance_key(entry.record)].append(entry)
    return groups


def _terms(value: str) -> set[str]:
    return set(_TOKEN.findall(re.sub(r"\bwfh\b", "workfromhome", normalize_status_phrases(value).casefold())))


def _field_value(value):
    if isinstance(value, str):
        return value.strip().casefold() or None
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def _usable(chunk: StoredChunk, scope: RequestContext, entities: Collection[str]) -> bool:
    citation = chunk_citation(chunk)
    return (
        chunk.document_status == "active"
        and chunk.review_status == "accepted"
        and chunk.product_id == scope.product_id
        and chunk.tenant_id == scope.tenant_id
        and chunk.module == scope.module
        and chunk.classification == scope.classification
        and chunk.entity_id in entities
        and bool(chunk.id.strip() and chunk.document_id.strip() and chunk.text.strip())
        and bool(citation.source_file.strip() and citation.source_page_or_row.strip())
        and bool(citation.employee_id.strip() and citation.attendance_date)
        and math.isfinite(chunk.extraction_confidence)
        and 0 <= chunk.extraction_confidence <= 1
    )


def _sorted_candidates(
    candidates: Collection[Candidate], score: Callable[[Candidate], tuple]
) -> tuple[Candidate, ...]:
    merged: dict[tuple, Candidate] = {}
    for candidate in sorted(candidates, key=score):
        chunk = candidate.chunk
        citation = chunk_citation(chunk)
        key = (
            chunk.document_id, chunk.document_version,
            chunk.record_id if chunk.record_id is not None else chunk.id,
            chunk.entity_id, citation.employee_id, citation.attendance_date,
            citation.source_file, citation.source_page_or_row, chunk.attendance_status,
            chunk.employee_name, chunk.department, chunk.check_in, chunk.check_out, chunk.total_hours,
        )
        previous = merged.get(key)
        if previous is None:
            merged[key] = candidate
        else:
            merged[key] = Candidate(
                previous.chunk, tuple(sorted(set(previous.sources + candidate.sources))), previous.vector_rank,
            )
    return tuple(merged.values())


def question_requirements(
    question: SearchQuestion, targets: tuple[str, ...],
) -> tuple[tuple[str, ...], set[str], set[str]]:
    raw_terms = _EMAIL.sub(" ", question.text).casefold()
    require_status = bool(re.search(r"\bstatus\b", raw_terms))
    if require_status:
        raw_terms = re.sub(r"\bstatus\b", " ", raw_terms)
    fields = tuple(name for name, pattern in _FIELDS.items() if pattern.search(raw_terms))
    for name in fields:
        raw_terms = _FIELDS[name].sub(" ", raw_terms)
    terms = _terms(raw_terms) - _STOP
    terms -= {"staff", "worker", "workers", "did", "were", "who"}
    if fields:
        terms.discard("time")
    terms -= set().union(*(_terms(name) for name in question.names))
    terms -= {word for word in terms if word.isdecimal() or word in {target.casefold() for target in targets}}
    requested_statuses = terms & _STATUS
    terms -= requested_statuses
    return (*fields, "attendance_status") if require_status else fields, requested_statuses, terms


def _projected_field(chunk: StoredChunk | AttendanceRecord, field: str):
    value = getattr(chunk, field)
    if field in {"department", "employee_name"}:
        return approved_label(value)
    if field in {"check_in", "check_out"}:
        return approved_clock(value)
    return _field_value(value)


def _record_terms(record) -> set[str]:
    status = record.attendance_status if isinstance(record, StoredChunk) else record.status
    return _terms(" ".join(filter(None, (approved_label(record.employee_name), approved_label(record.department),
                                            status, approved_label(record.employee_id)))))


def assess_document(
    store: MetadataStore,
    scope: RequestContext,
    entities: Collection[str],
    question: SearchQuestion,
    candidates: Collection[Candidate],
    targets: tuple[str, ...],
    *, complete_status_roster: bool = False,
) -> Selection:
    fields, requested_statuses, terms = question_requirements(question, targets)
    require_status = "attendance_status" in fields
    fields = tuple(field for field in fields if field != "attendance_status")
    if len(terms) > 24 or not (targets or question.window or fields or require_status or requested_statuses or terms):
        return Selection(reason="insufficient_relevance")
    subject_order = {employee_id: i for i, employee_id in enumerate(targets)}
    # Hits with inconsistent versions of the same chunk ID cannot serve as evidence.
    by_id: dict[str, Candidate] = {}
    corrupt_ids = set()
    for candidate in candidates:
        key = candidate.chunk.id
        previous = by_id.get(key)
        if previous is None:
            by_id[key] = candidate
        elif previous.chunk != candidate.chunk:
            corrupt_ids.add(key)
        else:
            ranks = [rank for rank in (previous.vector_rank, candidate.vector_rank) if rank is not None]
            by_id[key] = Candidate(
                candidate.chunk, tuple(sorted(set(previous.sources + candidate.sources))),
                min(ranks) if ranks else None,
            )
    ranked: list[Candidate] = []
    scoring: dict[str, tuple] = {}
    for candidate in by_id.values():
        chunk = candidate.chunk
        if chunk.id in corrupt_ids or not _usable(chunk, scope, entities):
            continue
        citation = chunk_citation(chunk)
        if targets and citation.employee_id not in subject_order:
            continue
        if question.window and not question.window[0] <= citation.attendance_date <= question.window[1]:
            continue
        if any(_projected_field(chunk, field) is None for field in fields):
            continue
        status = (chunk.attendance_status or "").replace("_", "")
        if (require_status and not status) or (requested_statuses and status not in requested_statuses):
            continue
        content = _record_terms(chunk)
        coverage = len(terms & content)
        # Explicit employee, status, and field constraints must all be supported.
        if terms and coverage < (len(terms) if requested_statuses or targets or fields or require_status
                                 else math.ceil(len(terms) * 2 / 3)):
            continue
        ranked.append(candidate)
        vector_rank = candidate.vector_rank if candidate.vector_rank is not None else math.inf
        rank = (
            subject_order.get(citation.employee_id, len(targets)),
            -coverage, vector_rank, chunk.document_id,
            citation.source_page_or_row, chunk.record_id or 0, chunk.id,
        )
        if chunk.id not in scoring or rank < scoring[chunk.id]:
            scoring[chunk.id] = rank

    selected = _sorted_candidates(ranked, lambda item: scoring[item.chunk.id])
    if not selected:
        return Selection(reason="insufficient_relevance")
    if set(targets) - {item.chunk.employee_id for item in selected}:
        return Selection(reason="incomplete_coverage")
    complete = True
    if complete_status_roster:
        window = question.window or ("0001-01-01", "9999-12-31")
        expected = {attendance_key(entry.record) for entry in store.scoped_attendance(scope, entities, window)
                    if (not requested_statuses or (entry.record.status or "").replace("_", "") in requested_statuses)
                    and (not targets or entry.record.employee_id in targets)
                    and (targets or requested_statuses or all(_projected_field(entry.record, field) is not None for field in fields))
                    and terms <= _record_terms(entry.record)}
        covered = {(item.chunk.entity_id, item.chunk.employee_id, chunk_citation(item.chunk).attendance_date) for item in selected}
        if expected - covered:
            if requested_statuses or targets or fields or require_status or re.search(r"\b(?:all|every)\b", question.text, re.I):
                return Selection(reason="incomplete_coverage")
            complete = False

    # Check canonical peers beyond candidate caps so another source cannot hide a conflict.
    keys = {
        (item.chunk.entity_id, item.chunk.employee_id, chunk_citation(item.chunk).attendance_date)
        for item in selected
    }
    days = [key[2] for key in keys]
    key_list = sorted(keys)
    peers = []
    for start in range(0, len(key_list), 128):
        peers.extend(store.scoped_attendance(
            scope, entities, (min(days), max(days)), facts=key_list[start:start + 128],
        ))
    values = defaultdict(set)
    for item in selected:
        chunk = item.chunk
        key = chunk.entity_id, chunk.employee_id, chunk_citation(chunk).attendance_date
        for field, value in [("status", chunk.attendance_status), *((field, getattr(chunk, field)) for field in fields)]:
            if (normalized := _field_value(value)) is not None:
                values[key, field].add(normalized)
    for key, group in group_attendance(peers).items():
        for entry in group:
            for field in ("status", *fields):
                if (value := _field_value(getattr(entry.record, field))) is not None:
                    values[key, field].add(value)
    if any(len(field_values) > 1 for field_values in values.values()):
        return Selection(reason="conflicting_evidence")

    exact = bool(targets) and all(
        any(item.chunk.employee_id == target and "keyword" in item.sources for item in selected)
        for target in targets
    )
    high = exact and all(item.chunk.extraction_confidence >= 0.8 for item in selected)
    return Selection(selected, CONFIDENCE["high" if high else "limited"], complete=complete)
