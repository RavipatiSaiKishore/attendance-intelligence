"""Route attendance questions within the permitted scope."""

from __future__ import annotations

import logging
from dataclasses import replace
from time import perf_counter
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.api.deps import PROTECTED_RESPONSES, AuthorizedCall, require_context
from app.audit.query import QueryExecutionFailure, record_query_start, run_audited_query
from app.audit.store import AuditUnavailable
from app.orchestration.chat_intent import GROQ_MODEL, ChatIntent, cloud_intent
from app.orchestration.semantic_rewrite import has_rewrite_cue, rewrite_evidence
from app.orchestration.query import Citation, normalize_filter_date
from app.orchestration.route import classify_route, retrieve
from app.retrieval.contracts import RetrievalRequest, RetrievalScope
from app.retrieval.diagnostics import emit_retrieval, embedding_metadata
from app.retrieval import telemetry
from app.retrieval.evidence import pack_evidence
from app.retrieval.packing import approved_label, project, source_key
from app.retrieval.rewrite import MAX_QUESTION_BYTES
from app.stores.metadata.errors import MetadataUnavailable

router = APIRouter()
_LOG = logging.getLogger("attendance.audit")


class QueryFilters(BaseModel):
    """Optional narrowing. These fields do not grant a tenant or an entity."""

    model_config = ConfigDict(extra="forbid")

    date: str | None = None
    entity_id: str | None = None


class QueryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    question: str
    product_id: str = Field(min_length=1)
    tenant_id: str = Field(min_length=1)
    entity_id: str = Field(min_length=1)
    module: str = Field(min_length=1)
    role: str = Field(min_length=1)
    classification: str = Field(min_length=1)
    filters: QueryFilters | None = None

    @field_validator("question")
    @classmethod
    def check_question_size(cls, question: str) -> str:
        try:
            size = len(question.encode("utf-8"))
        except UnicodeEncodeError:
            raise ValueError("question must be valid UTF-8") from None
        if size > MAX_QUESTION_BYTES:
            raise ValueError("question exceeds the UTF-8 size limit")
        return question


class QueryResponse(BaseModel):
    request_id: str
    answer: str
    citations: list[Citation]
    confidence: float
    retrieval_mode: Literal["structured", "document", "hybrid"]
    outcome: Literal["answered", "unavailable"]
    tenant_id: str
    entity_id: str
    role: str
    present_employee_ids: list[str]
    departments: list[str]
    attended: int | None = None
    expected_days: int | None = None


class QueryDependencyError(BaseModel):
    detail: str
    request_id: str


@router.post("/query/intent", responses=PROTECTED_RESPONSES)
def query_intent(
    request: Request, body: QueryRequest, authorized: AuthorizedCall = Depends(require_context),
    date_follow_up: bool = False,
) -> dict[str, ChatIntent]:
    on_date, entity_filter = _filters(body, authorized)
    audit_request = RetrievalRequest(
        request_id=authorized.request_id,
        scope=RetrievalScope.model_validate(authorized.context.model_dump()),
        permitted_entities=authorized.entity_ids,
        question="",
        route="none",
        on_date=on_date,
        entity_filter=entity_filter,
    )
    audit = request.app.state.query_audit
    key = request.app.state.groq_api_key.get_secret_value()
    details = {"kind": "intent_classification", "provider": "groq", "model": GROQ_MODEL,
               "date_follow_up": date_follow_up}
    try:
        audit.append(audit_request, "start", details)
        with telemetry.query_trace(request.app.state.query_budget_seconds):
            with telemetry.timed("intent"):
                decision = cloud_intent(body.question, key, date_follow_up)
            audit.append(audit_request, "terminal", {
                **details, "operation": decision.operation, "outcome": decision.reason,
                "operational": telemetry.snapshot(),
            })
    except AuditUnavailable:
        _LOG.warning("intent_audit_unavailable request_id=%s", authorized.request_id)
        return {"operation": "other"}
    return {"operation": decision.operation}


@router.post(
    "/query",
    response_model=QueryResponse,
    responses={
        **PROTECTED_RESPONSES,
        200: {"headers": {"X-Attendance-Clarification": {
            "description": "Optional reason code indicating which input could be clarified after an unavailable answer.",
            "schema": {"type": "string"},
        }}},
        400: {"description": "The date filter is not a calendar day."},
        503: {
            "model": QueryDependencyError,
            "description": (
                "Required attendance data or query audit storage is temporarily unavailable. "
                "The detail is attendance_metadata_unavailable or query_audit_unavailable."
            ),
        },
    },
)
def query(
    request: Request,
    body: QueryRequest,
    authorized: AuthorizedCall = Depends(require_context),
) -> QueryResponse:
    with telemetry.query_trace(request.app.state.query_budget_seconds):
        return _query(request, body, authorized)


def _query(request: Request, body: QueryRequest, authorized: AuthorizedCall) -> QueryResponse:
    started = perf_counter()
    on_date, entity_filter = _filters(body, authorized)
    scope = RetrievalScope.model_validate(authorized.context.model_dump())
    store = request.app.state.store

    def validate_rewrite_subjects(prepared):
        entities = authorized.entity_ids if entity_filter is None else {entity_filter}
        try:
            ids = set(prepared.ids)
            for name in prepared.names:
                matches = store.matching_employee_ids(scope, entities, name, prepared.window)
                if len(matches) != 1:
                    return False
                ids.add(matches[0])
            if ids:
                return all(len(store.scoped_employee_entities(scope, entities, employee_id, prepared.window)) == 1
                           for employee_id in ids)
            return bool(store.scoped_chunk_ids(scope, entities, prepared.window))
        except MetadataUnavailable:
            return False

    retrieval_request = RetrievalRequest(
        request_id=authorized.request_id,
        scope=scope,
        permitted_entities=authorized.entity_ids,
        question=body.question,
        route=classify_route(body.question),
        on_date=on_date,
        entity_filter=entity_filter,
    )
    embedding = embedding_metadata(request.app.state.vector_index)
    key = request.app.state.groq_api_key.get_secret_value()
    start_recorded = retrieval_request.route in {"document", "hybrid"} and (
        request.app.state.vector_index.requires_verified_readiness or (bool(key) and has_rewrite_cue(body.question))
    )
    if start_recorded:
        try:
            record_query_start(request.app.state.query_audit, request.app.state.generation, retrieval_request,
                               embedding, started=started)
        except AuditUnavailable:
            raise HTTPException(status_code=503, detail="query_audit_unavailable") from None
    with telemetry.timed("rewrite"):
        rewrite = rewrite_evidence(body.question, on_date, key, validate_subjects=validate_rewrite_subjects)
    retrieval_request = replace(
        retrieval_request,
        semantic_question=rewrite.question,
        rewrite_reason=rewrite.reason,
        rewrite_attempted=rewrite.attempted,
    )
    response = None

    def prepare_response(result):
        nonlocal response
        response = QueryResponse(
            request_id=result.request.request_id,
            answer=result.answer,
            citations=list(result.citations),
            confidence=result.confidence,
            retrieval_mode=result.retrieval_mode,
            outcome=result.outcome,
            tenant_id=scope.tenant_id,
            entity_id=entity_filter or scope.entity_id,
            role=scope.role,
            present_employee_ids=[
                approved_label(value) or "[redacted]" for value in result.facts.present_employee_ids
            ],
            departments=list(result.facts.departments),
            attended=result.facts.attended,
            expected_days=result.facts.expected_days,
        )
        return request.app.state.response_attestations.issue(response.model_dump(mode="json"), result)

    def retrieve_current():
        return retrieve(retrieval_request, store, request.app.state.search_cache, request.app.state.vector_index)

    def apply_feedback(result, *, refresh, current_revision):
        return request.app.state.feedback_store.apply(
            result, request.app.state.response_attestations, request.app.state.query_audit,
            refresh=refresh, current_revision=current_revision,
        )

    def sources_current(entries, fields):
        if not entries or any(not entry.chunk_id for entry in entries):
            return False
        chunks = store.scoped_chunks_by_ids(
            scope, retrieval_request.effective_entities, [entry.chunk_id for entry in entries],
        )
        current = {entry.chunk_id: project(entry) for entry in pack_evidence((), tuple(chunks), clock_fields=fields)}
        for entry in entries:
            fresh = current.get(entry.chunk_id)
            if fresh is None or source_key(fresh) != source_key(entry):
                return False
            if any(getattr(fresh, name) != getattr(entry, name) for name in ("employee_id", "entity_id", "attendance_date", "source_file", "source_page_or_row", *fields)):
                return False
        return True

    try:
        decision = run_audited_query(
            request.app.state.query_audit,
            request.app.state.generation,
            retrieval_request,
            embedding=embedding,
            start_recorded=start_recorded,
            retrieve=retrieve_current,
            sources_current=sources_current,
            prepare_response=prepare_response,
            apply_feedback=apply_feedback,
            current_revision=lambda: store.corpus_revision(scope, retrieval_request.effective_entities),
            refresh=lambda: retrieve(
                retrieval_request, store, request.app.state.search_cache, request.app.state.vector_index,
                retry_once=False,
            ),
        )
    except AuditUnavailable:
        _LOG.warning("query_audit_unavailable request_id=%s", authorized.request_id)
        raise HTTPException(status_code=503, detail="query_audit_unavailable") from None
    except QueryExecutionFailure:
        _LOG.error("internal_query_error request_id=%s", authorized.request_id)
        raise HTTPException(status_code=500, detail="internal_server_error") from None

    result = decision.result
    emit_retrieval(
        retrieval_request, result, round((perf_counter() - started) * 1000, 3),
        rendering=decision.rendered_by, embedding=embedding,
    )
    if decision.status_code == 503:
        raise HTTPException(status_code=503, detail="attendance_metadata_unavailable")
    if result.outcome == "unavailable":
        for reason in ("ambiguous_employee", "unresolved_employee", "missing_employee", "invalid_question_date",
                       "conflicting_dates", "missing_question_date", "evidence_budget", "incomplete_coverage", "unsupported_constraint"):
            if reason in result.reasons:
                request.state.clarification = reason
                break
    return response


def _filters(body: QueryRequest, authorized: AuthorizedCall) -> tuple[str | None, str | None]:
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
