"""Project only request-bound, approved document evidence into provider input."""

import json
from collections.abc import Callable
from dataclasses import dataclass, field, replace
from typing import Literal, get_args

from app.domain.models import AttendanceStatus
from app.generation.contracts import GenerationTask, ProviderRequest
from app.generation.coordinator import GenerationCoordinator, ProviderAttempt
from app.generation.rendering import render_presentation
from app.generation.validation import ValidationReason, check_response
from app.retrieval import limits, telemetry
from app.retrieval.contracts import EvidenceEntry, EvidenceField, RetrievalRequest, RetrievalResult
from app.retrieval.evidence import citation_key, valid_day
from app.retrieval.packing import has_verified_projection, packed_citation


def prepare_provider_request(request: RetrievalRequest, result: RetrievalResult, *, alias_subjects: bool = False) -> ProviderRequest | None:
    coverage = result.document_coverage
    pack = result.evidence_pack
    if (
        result.request != request
        or not request.request_id
        or pack.request_id != request.request_id
        or not result.generation_allowed
        or result.outcome != "answered"
        or result.document_outcome != "answered"
        or request.route not in {"document", "hybrid"}
        or result.retrieval_mode != request.route
        or (request.route == "hybrid" and (
            result.structured_outcome != "answered"
            or not result.structured_answer
            or not result.structured_citations
        ))
        or coverage is None
    ):
        return None

    try:
        if not has_verified_projection(pack):
            return None
    except (TypeError, ValueError):
        return None

    if any(
        entry.entity_id not in request.effective_entities
        or not entry.document_id
        or type(entry.document_version) is not int
        or entry.document_version < 1
        or (entry.record_id is None and not entry.chunk_id)
        or not entry.source_file
        or not entry.source_page_or_row
        for entry in pack.entries
    ):
        return None

    allowed_citations = {citation_key(citation) for citation in result.citations}
    documents = tuple(
        entry for entry in pack.entries if {"keyword", "vector"}.intersection(entry.retrieval_sources)
    )
    if not documents or tuple(entry.citation_id for entry in documents) != coverage.citation_ids:
        return None

    fields = set(coverage.fields)
    allowed_statuses = get_args(AttendanceStatus)
    if not fields.issubset(get_args(EvidenceField)) or not set(coverage.statuses).issubset(allowed_statuses):
        return None
    if coverage.statuses:
        fields.add("status")
    if not set(coverage.employees).issubset(entry.employee_id for entry in documents):
        return None
    if not set(coverage.statuses).issubset(entry.status for entry in documents):
        return None

    projection = []
    aliases: dict[tuple[str, str], str] = {}
    citation_aliases = []
    for entry in documents:
        day = entry.attendance_date
        if (
            not entry.employee_id
            or day is None
            or not valid_day(day)
            or citation_key(packed_citation(entry)) not in allowed_citations
            or (coverage.employees and entry.employee_id not in coverage.employees)
            or (coverage.statuses and entry.status not in coverage.statuses)
            or (request.on_date is not None and day != request.on_date)
            or (coverage.window is not None and not coverage.window[0] <= day <= coverage.window[1])
        ):
            return None
        values = {field: getattr(entry, field) for field in sorted(fields)}
        if any(value is None for value in values.values()) or (
            "status" in values and values["status"] not in allowed_statuses
        ):
            return None
        subject = entry.employee_id
        if alias_subjects:
            subject = aliases.setdefault((entry.entity_id, entry.employee_id), f"S{len(aliases) + 1:03d}")
            citation_aliases.append((entry.citation_id, subject))
            if "employee_name" in values:
                values["employee_name"] = subject
        projection.append({
            "citation_id": entry.citation_id,
            "facts": {"employee_id": subject, "attendance_date": day, **values},
        })

    evidence_json = json.dumps(projection, ensure_ascii=True, allow_nan=False, separators=(",", ":"))
    if len(evidence_json.encode("utf-8")) > limits.MAX_PACKED_BYTES:
        return None
    task = GenerationTask(
        presentation="attendance_fields" if fields else "source_reference",
        fields=tuple(sorted(fields)),
        employees=tuple(alias for (_, employee_id), alias in aliases.items() if employee_id in coverage.employees) if alias_subjects else coverage.employees,
        statuses=coverage.statuses,
        dates=tuple(sorted({entry.attendance_date for entry in documents})),
    )
    return ProviderRequest(task=task, evidence_json=evidence_json, subject_aliases=tuple(citation_aliases))


Fallback = Literal[
    "provider_disabled", "retrieval_unavailable", "generation_ineligible",
    "provider_unavailable", "validation_failed", "evidence_changed",
    "dependency_failure", "internal_error",
]


@dataclass
class DecisionTrace:
    """Request-local codes and identifiers. Provider text never enters the trace."""

    prompt_version: str | None = None
    attempts: list[ProviderAttempt] = field(default_factory=list)
    validation_reason: ValidationReason = "not_attempted"
    fallback: Fallback | None = None
    rendered_by: Literal["deterministic", "generated"] = "deterministic"


def complete_answer(
    coordinator: GenerationCoordinator,
    request: RetrievalRequest,
    baseline: RetrievalResult,
    *,
    current_revision: Callable[[], str],
    sources_current: Callable[[tuple[EvidenceEntry, ...], tuple[EvidenceField, ...]], bool],
    refresh: Callable[[], RetrievalResult],
    before_provider: Callable[[], None],
    trace: DecisionTrace,
) -> RetrievalResult:
    if baseline.outcome != "answered":
        trace.fallback = "retrieval_unavailable"
        return baseline
    if not coordinator.enabled:
        trace.fallback = "provider_disabled"
        return baseline
    deadline = coordinator.deadline()
    issued = prepare_provider_request(request, baseline, alias_subjects=coordinator.requires_subject_aliases)
    if issued is None or baseline.document_revision is None:
        trace.fallback = "generation_ineligible"
        return baseline

    before = current_revision()
    verified = None
    if before == baseline.document_revision:
        trace.prompt_version = coordinator.prompt_version
        before_provider()
        selected_ids = set(baseline.document_coverage.citation_ids)
        selected = tuple(entry for entry in baseline.packed_evidence if entry.citation_id in selected_ids)

        def still_authorized() -> bool:
            if current_revision() == before and sources_current(selected, issued.task.fields):
                return True
            trace.fallback = "evidence_changed"
            return False

        with telemetry.timed("generation"):
            response = coordinator.invoke(
                issued, deadline=deadline, observe=trace.attempts.append, can_dispatch=still_authorized,
            )
        if response is None:
            if trace.attempts:
                trace.validation_reason = "no_output"
            if trace.fallback is None:
                trace.fallback = "provider_unavailable"
        else:
            decision = check_response(response, issued, baseline)
            trace.validation_reason = decision.reason
            verified = decision.presentation
            if verified is None:
                trace.fallback = "validation_failed"
    else:
        trace.fallback = "evidence_changed"

    # Replay the authorized deterministic pipeline once, including after provider failure.
    refresh_revision = current_revision()
    fresh = refresh()
    if "metadata_unavailable" in fresh.reasons and fresh.outcome == "unavailable":
        trace.fallback = "dependency_failure"
        return fresh
    if current_revision() != refresh_revision:
        trace.fallback = "evidence_changed"
        return RetrievalResult(
            request=request, retrieval_mode=baseline.retrieval_mode,
            outcome="unavailable", answer="Attendance evidence changed during the request. Please try again.",
            confidence=0, reasons=("corpus_changed",),
        )
    if refresh_revision != before or replace(fresh, stage_ms=()) != replace(baseline, stage_ms=()):
        trace.fallback = "evidence_changed"
        return fresh
    if verified is None:
        return fresh
    rendered_fields = issued.task.fields
    if "status" in rendered_fields and "employee_name" not in rendered_fields:
        rendered_fields = (*rendered_fields, "employee_name")
    if not sources_current(verified.entries, rendered_fields) or current_revision() != refresh_revision:
        trace.fallback = "evidence_changed"
        return RetrievalResult(
            request=request, retrieval_mode=baseline.retrieval_mode,
            outcome="unavailable", answer="Attendance evidence changed during the request. Please try again.",
            confidence=0, reasons=("corpus_changed",),
        )
    result = render_presentation(fresh, issued.task, verified)
    trace.rendered_by = "generated"
    return result
