"""Run an authorized query and commit its decision before exposing an answer."""

import hashlib
import json
from collections.abc import Callable
from dataclasses import asdict, dataclass
from time import perf_counter

from app.audit.store import AuditUnavailable, QueryAuditStore
from app.generation.coordinator import GenerationCoordinator
from app.generation.service import DecisionTrace, complete_answer
from app.generation.validation import VALIDATION_VERSION
from app.retrieval.contracts import EvidenceEntry, EvidenceField, RetrievalRequest, RetrievalResult
from app.retrieval.limits import MAX_PACKED_ENTRIES, MAX_PUBLIC_AUDIT_SOURCES, RETRIEVAL_VERSION
from app.stores.metadata.errors import MetadataUnavailable

class QueryExecutionFailure(RuntimeError):
    """A query failed unexpectedly after its terminal event was recorded."""


@dataclass(frozen=True)
class AuditedResult:
    result: RetrievalResult | None
    status_code: int
    rendered_by: str


def _packed(result: RetrievalResult | None) -> list[dict]:
    return [
        _source_ref(entry.document_id, entry.document_version, entry.record_id, entry.chunk_id)
        for entry in result.packed_evidence[:MAX_PACKED_ENTRIES]
    ] if result is not None else []


def _source_ref(document_id, version, record_id, chunk_id) -> dict:
    return {
        "document_id": document_id, "version": version, "record_id": record_id, "chunk_id": chunk_id,
    }


def _public_sources(result: RetrievalResult | None) -> dict:
    sources = []
    for citation in result.citations if result is not None else ():
        if citation.source_identity is not None:
            sources.append(_source_ref(*citation.source_identity, *citation.source_row))
    return {
        "public_sources": sources[:MAX_PUBLIC_AUDIT_SOURCES],
        "public_source_count": len(sources),
        "public_source_digest": (
            hashlib.sha256(json.dumps(sources, separators=(",", ":")).encode()).hexdigest()
            if len(sources) > MAX_PUBLIC_AUDIT_SOURCES else None
        ),
    }


def run_audited_query(
    audit: QueryAuditStore,
    coordinator: GenerationCoordinator,
    request: RetrievalRequest,
    *,
    retrieve: Callable[[], RetrievalResult],
    current_revision: Callable[[], str],
    sources_current: Callable[[tuple[EvidenceEntry, ...], tuple[EvidenceField, ...]], bool],
    refresh: Callable[[], RetrievalResult],
    prepare_response: Callable[[RetrievalResult], dict],
    apply_feedback: Callable[..., tuple[RetrievalResult, dict]],
) -> AuditedResult:
    started = perf_counter()
    trace = DecisionTrace()
    baseline = None
    latest = None
    result = None
    status_code = 200
    unexpected = False
    response_metadata = {}
    feedback: dict = {"status": "not_evaluated"}

    def before_provider() -> None:
        audit.append(request, "start", {
            "requested_route": request.route, "retrieval_version": RETRIEVAL_VERSION,
            "prompt_version": trace.prompt_version, "validation_version": VALIDATION_VERSION,
            "packed_sources": _packed(baseline), "outcome": "started",
            "configured_targets": coordinator.configured_targets(),
            "elapsed_ms": round((perf_counter() - started) * 1000, 3),
        })

    def reread() -> RetrievalResult:
        nonlocal latest
        latest = refresh()
        return latest

    try:
        baseline = retrieve()
        result = complete_answer(
            coordinator, request, baseline, current_revision=current_revision, refresh=reread,
            sources_current=sources_current, before_provider=before_provider, trace=trace,
        )
        base = result
        result, feedback = apply_feedback(
            result, refresh=lambda: latest if latest is not None else reread(), current_revision=current_revision,
        )
        if result is not base and feedback["status"] != "applied":
            trace.rendered_by = "deterministic"
        if result.outcome == "unavailable" and "metadata_unavailable" in result.reasons:
            status_code = 503
            trace.fallback = "dependency_failure"
        else:
            response_metadata = prepare_response(result)
    except AuditUnavailable:
        raise
    except MetadataUnavailable:
        status_code = 503
        trace.fallback = "dependency_failure"
    except Exception:
        status_code = 500
        trace.fallback = "internal_error"
        unexpected = True

    outcome = "dependency_failed" if status_code == 503 else "error" if unexpected else result.outcome
    retrieval = result or latest or baseline
    audit.append(request, "terminal", {
        "requested_route": request.route,
        "final_mode": result.retrieval_mode if result is not None else None,
        "retrieval_version": RETRIEVAL_VERSION,
        "stage_ms": {
            **(dict(retrieval.stage_ms) if retrieval is not None else {}),
            "total": round((perf_counter() - started) * 1000, 3),
        },
        "packed_sources": _packed(baseline),
        **_public_sources(result if status_code == 200 else None),
        "attempt_count": sum(attempt.dispatched for attempt in trace.attempts),
        "provider_attempts": [asdict(attempt) for attempt in trace.attempts],
        "prompt_version": trace.prompt_version,
        "validation_version": VALIDATION_VERSION,
        "validation_reason": trace.validation_reason,
        "fallback": trace.fallback,
        "rendering": trace.rendered_by if status_code == 200 else None,
        "retrieval_reasons": list(retrieval.reasons) if retrieval is not None else [],
        "confidence": result.confidence if status_code == 200 else 0,
        "outcome": outcome,
        "status_code": status_code,
        "feedback": feedback,
        **response_metadata,
    })
    if unexpected:
        raise QueryExecutionFailure("Query execution failed.") from None
    return AuditedResult(result, status_code, trace.rendered_by)
