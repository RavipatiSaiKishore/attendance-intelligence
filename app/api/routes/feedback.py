"""Verify a review submission against its scoped query response."""

import json
import logging
from datetime import UTC, date, datetime, timedelta
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.routing import APIRoute
from pydantic import BaseModel, ConfigDict, Field, StringConstraints
from starlette.requests import ClientDisconnect

from app.api.deps import AuthorizedCall, require_context
from app.api.routes.query import QueryDependencyError, QueryResponse
from app.audit.store import AuditUnavailable
from app.domain.models import AttendanceStatus, RequestContext
from app.feedback import (
    FeedbackConflict, FeedbackExampleNotFound, FeedbackReferenceExpired, FeedbackStorageUnavailable,
    InvalidIdealOutput, fingerprint,
)
from app.retrieval.contracts import Citation

_MAX_BODY_BYTES = 262144
_LOG = logging.getLogger("attendance.audit")
_MAX_CITATIONS = 512
_STRICT = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)
_Id = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")]
_ExampleId = Annotated[str, StringConstraints(pattern=r"^[0-9a-f]{64}$")]
_IdempotencyKey = Annotated[str, Header(alias="Idempotency-Key", pattern=r"^[A-Za-z0-9_.-]{1,128}$")]
_Label = Annotated[str, StringConstraints(min_length=1, max_length=120)]
_Clock = Annotated[str, StringConstraints(pattern=r"^(?:[01][0-9]|2[0-3]):[0-5][0-9](?::[0-5][0-9])?$")]


def _unique_keys(items):
    result = {}
    for name, value in items:
        if name in result:
            raise ValueError("Duplicate field.")
        result[name] = value
    return result


def _invalid_constant(_):
    raise ValueError("Nonfinite value.")


def _validate_json_tree(value, depth: int = 0) -> None:
    if depth > 12:
        raise ValueError("Excessive nesting.")
    if isinstance(value, dict):
        for key, child in value.items():
            key.encode("utf-8")
            _validate_json_tree(child, depth + 1)
    elif isinstance(value, list):
        for child in value:
            _validate_json_tree(child, depth + 1)
    elif isinstance(value, str):
        value.encode("utf-8")


class FeedbackRoute(APIRoute):
    def get_route_handler(self):
        handle = super().get_route_handler()

        async def bounded_request(request: Request):
            presented = request.headers.get("X-API-Key")
            caller = request.app.state.registry.authenticate(presented)
            if caller is None:
                raise HTTPException(401, "unknown_key" if presented and presented.strip() else "missing_key")
            if caller.feedback_reviewer_id is None:
                raise HTTPException(403, "feedback_reviewer_required")
            if request.method == "GET":
                return await handle(request)
            if request.headers.get("content-type", "").split(";", 1)[0].strip().lower() != "application/json":
                raise HTTPException(415, "feedback_json_required")

            body = bytearray()
            try:
                async for chunk in request.stream():
                    if len(body) + len(chunk) > _MAX_BODY_BYTES:
                        raise HTTPException(413, "feedback_body_too_large")
                    body.extend(chunk)
                if not body:
                    raise ValueError("Empty request.")
                payload = json.loads(body.decode("utf-8"), object_pairs_hook=_unique_keys, parse_constant=_invalid_constant)
                _validate_json_tree(payload)
            except (ValueError, RecursionError, ClientDisconnect):
                raise HTTPException(422, "invalid_feedback_body") from None

            async def receive():
                return {"type": "http.request", "body": bytes(body), "more_body": False}

            return await handle(Request(request.scope, receive))

        return bounded_request


class FeedbackCitation(Citation):
    model_config = _STRICT
    source_file: str = Field(min_length=1, max_length=512)
    source_page_or_row: str = Field(min_length=1, max_length=160)
    employee_id: str = Field(max_length=160)
    attendance_date: str = Field(max_length=10)


class OriginalResponse(QueryResponse):
    model_config = _STRICT
    request_id: _Id
    answer: str = Field(min_length=1, max_length=131072)
    citations: list[FeedbackCitation] = Field(max_length=_MAX_CITATIONS)
    present_employee_ids: list[_Label] = Field(max_length=_MAX_CITATIONS)
    departments: list[str] = Field(max_length=_MAX_CITATIONS)
    attended: int | None
    expected_days: int | None


class IdealClaim(BaseModel):
    model_config = _STRICT
    citation_indexes: list[Annotated[int, Field(ge=0, lt=_MAX_CITATIONS)]] = Field(min_length=1, max_length=16)
    employee_id: _Label
    attendance_date: Annotated[str, StringConstraints(pattern=r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")]
    status: AttendanceStatus | None = None
    department: _Label | None = None
    employee_name: _Label | None = None
    check_in: _Clock | None = None
    check_out: _Clock | None = None
    total_hours: Annotated[float, Field(ge=0)] | None = None


class IdealOutput(BaseModel):
    model_config = _STRICT
    layout: Literal["evidence_first"]
    claims: list[IdealClaim] = Field(min_length=1, max_length=_MAX_CITATIONS)
    attended: Annotated[int, Field(ge=0)] | None = None
    expected_days: Annotated[int, Field(ge=0)] | None = None


class FeedbackRequest(RequestContext):
    model_config = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False, str_strip_whitespace=False)
    query_request_id: _Id
    original_response: OriginalResponse
    original_question: str | None = Field(default=None, min_length=1, max_length=4096)
    feedback: str = Field(min_length=1, max_length=4096)
    ideal_final_output: IdealOutput
    expected_version: int = Field(default=0, ge=0, lt=2147483647)


class FeedbackActivation(BaseModel):
    request_id: str
    query_request_id: str
    example_id: str
    version: int
    scope: RequestContext
    effective_entities: list[str]
    validation_status: Literal["validated"] = "validated"
    status: Literal["active", "superseded", "deactivated"]
    activation_event_id: str


router = APIRouter(route_class=FeedbackRoute)


class FeedbackDeactivation(RequestContext):
    model_config = ConfigDict(strict=True, extra="forbid")
    expected_version: int = Field(gt=0, le=2147483647)


class FeedbackRollback(FeedbackDeactivation):
    expected_version: int = Field(ge=0, le=2147483647)
    target_version: int = Field(gt=0, le=2147483647)


class FeedbackLifecycle(BaseModel):
    request_id: str
    query_request_id: str
    example_id: str
    version: int
    scope: RequestContext
    effective_entities: list[str]
    governance_event_id: str
    decision: Literal["deactivated", "rolled_back"]
    previous_active_version: int | None
    active_version: int | None


class FeedbackExampleStatus(BaseModel):
    example_id: str
    version: int
    status: Literal["active", "deactivated"]


_LIFECYCLE_ERRORS = {
    401: {"model": QueryDependencyError, "description": "Missing or unknown API key."},
    403: {"model": QueryDependencyError, "description": "Reviewer capability or requested scope is denied."},
    404: {"model": QueryDependencyError, "description": "Example or version is unknown or outside the authorized scope."},
    409: {"model": QueryDependencyError, "description": "Version, idempotency, policy, or source evidence conflict."},
    413: {"model": QueryDependencyError, "description": "Feedback body exceeds the byte limit."},
    415: {"model": QueryDependencyError, "description": "Feedback requires JSON."},
    422: {"model": QueryDependencyError, "description": "Feedback payload is invalid."},
    500: {"model": QueryDependencyError, "description": "An unexpected feedback lifecycle operation failed."},
    503: {"model": QueryDependencyError, "description": "Query audit or feedback storage is temporarily unavailable."},
}


@router.get("/feedback/{example_id}", response_model=FeedbackExampleStatus,
            responses={code: _LIFECYCLE_ERRORS[code] for code in (401, 403, 404, 503)})
def feedback_status(request: Request, example_id: _ExampleId, authorized: AuthorizedCall = Depends(require_context)):
    try:
        return request.app.state.feedback_store.example_status(example_id, authorized)
    except FeedbackExampleNotFound:
        raise HTTPException(404, "feedback_example_not_found") from None
    except FeedbackStorageUnavailable:
        raise HTTPException(503, "feedback_storage_unavailable") from None


def _operation_keys(request, authorized, idempotency_key, operation):
    if not authorized.feedback_reviewer_id:
        raise HTTPException(403, "feedback_reviewer_required")
    if len(request.headers.getlist("Idempotency-Key")) != 1:
        raise HTTPException(422, "invalid_feedback_idempotency_key")
    return fingerprint([
        authorized.context.product_id, authorized.context.tenant_id, authorized.feedback_reviewer_id, operation,
    ]), fingerprint(idempotency_key)


@router.post("/feedback/{example_id}/deactivate", response_model=FeedbackLifecycle, responses=_LIFECYCLE_ERRORS)
def deactivate_feedback(
    request: Request, example_id: _ExampleId, body: FeedbackDeactivation, idempotency_key: _IdempotencyKey,
    authorized: AuthorizedCall = Depends(require_context),
) -> FeedbackLifecycle:
    return _change_feedback_status(request, example_id, body, idempotency_key, authorized, "deactivate", None)


@router.post("/feedback/{example_id}/rollback", response_model=FeedbackLifecycle, responses=_LIFECYCLE_ERRORS)
def rollback_feedback(
    request: Request, example_id: _ExampleId, body: FeedbackRollback, idempotency_key: _IdempotencyKey,
    authorized: AuthorizedCall = Depends(require_context),
) -> FeedbackLifecycle:
    return _change_feedback_status(request, example_id, body, idempotency_key, authorized, "rollback", body.target_version)


def _change_feedback_status(request, example_id, body, idempotency_key, authorized, operation, target):
    reviewer_key, key = _operation_keys(request, authorized, idempotency_key, operation)
    digest = fingerprint([example_id, body.model_dump(mode="json")])
    try:
        committed = request.app.state.feedback_store.change_status(
            authorized=authorized, reviewer_key=reviewer_key, key=key, digest=digest, example_id=example_id,
            expected_version=body.expected_version, target_version=target,
            audit=request.app.state.query_audit, attestations=request.app.state.response_attestations,
        )
    except FeedbackExampleNotFound:
        raise HTTPException(404, "feedback_example_not_found") from None
    except FeedbackConflict as exc:
        raise HTTPException(409, str(exc)) from None
    except AuditUnavailable:
        raise HTTPException(503, "query_audit_unavailable") from None
    except FeedbackStorageUnavailable:
        raise HTTPException(503, "feedback_storage_unavailable") from None
    except Exception:
        _LOG.error("feedback_lifecycle_error request_id=%s", authorized.request_id)
        raise HTTPException(500, "internal_server_error") from None
    return FeedbackLifecycle(request_id=authorized.request_id, scope=authorized.context, **committed)


@router.post(
    "/feedback", response_model=FeedbackActivation,
    responses={
        401: {"description": "Missing or unknown API key."},
        403: {"description": "Reviewer capability or requested scope is denied."},
        404: {"description": "Query reference is unknown, expired, or outside the authorized scope."},
        409: {"description": "Reference or evidence changed, an idempotency key was reused, or the expected version is stale."},
        413: {"description": "Feedback body exceeds the byte limit."},
        415: {"description": "Feedback requires JSON."},
        422: {"model": QueryDependencyError, "description": "Feedback payload is invalid."},
        503: {"model": QueryDependencyError, "description": "Query audit or feedback storage is temporarily unavailable."},
    },
)
def activate_feedback(
    request: Request, body: FeedbackRequest,
    idempotency_key: _IdempotencyKey,
    authorized: AuthorizedCall = Depends(require_context),
) -> FeedbackActivation:
    if not authorized.feedback_reviewer_id:
        raise HTTPException(403, "feedback_reviewer_required")
    try:
        if not body.feedback.strip() or len(body.feedback.encode("utf-8")) > 4096:
            raise ValueError("Invalid feedback size.")
        if body.original_question is not None and len(body.original_question.encode("utf-8")) > 4096:
            raise ValueError("Invalid question size.")
        for claim in body.ideal_final_output.claims:
            date.fromisoformat(claim.attendance_date)
    except ValueError:
        raise HTTPException(422, "invalid_feedback_body") from None
    if body.original_response.request_id != body.query_request_id:
        raise HTTPException(409, "feedback_response_mismatch")
    reviewer_key, key = _operation_keys(request, authorized, idempotency_key, "activate")
    digest = fingerprint(body.model_dump(mode="json"))
    store = request.app.state.feedback_store
    try:
        committed = store.lookup(reviewer_key, key, digest, authorized)
        if committed is None:
            committed = _activate_reference(request, body, authorized, reviewer_key, key, digest)
    except FeedbackReferenceExpired:
        raise HTTPException(404, "feedback_reference_not_found") from None
    except FeedbackConflict as exc:
        raise HTTPException(409, str(exc)) from None
    except InvalidIdealOutput as exc:
        raise HTTPException(422, str(exc)) from None
    except FeedbackStorageUnavailable:
        raise HTTPException(503, "feedback_storage_unavailable") from None
    return FeedbackActivation(
        request_id=authorized.request_id, query_request_id=body.query_request_id, scope=authorized.context, **committed,
    )


def _activate_reference(request, body, authorized, reviewer_key, key, digest):
    try:
        events = request.app.state.query_audit.read(
            body.query_request_id, authorized.context, authorized.entity_ids,
        )
    except AuditUnavailable:
        raise HTTPException(503, "query_audit_unavailable") from None
    attestations = request.app.state.response_attestations
    cutoff = datetime.now(UTC) - timedelta(seconds=attestations.max_age_seconds)
    if not events or events[-1].occurred_at < cutoff:
        raise HTTPException(404, "feedback_reference_not_found")
    terminal = events[-1]
    payload = terminal.payload
    attestation = payload.get("response_attestation")
    if (
        terminal.event_type != "terminal" or payload.get("status_code") != 200 or payload.get("outcome") != "answered"
        or not attestations.can_verify(attestation) or not payload.get("intent_fingerprint")
    ):
        raise HTTPException(409, "feedback_reference_unverifiable")
    if not attestations.verify(
        attestation, body.original_response.model_dump(mode="json"), authorized.context, terminal.effective_entities,
    ):
        raise HTTPException(409, "feedback_response_mismatch")
    citation_count = len(body.original_response.citations)
    for claim in body.ideal_final_output.claims:
        indexes = claim.citation_indexes
        if len(set(indexes)) != len(indexes) or any(index >= citation_count for index in indexes):
            raise HTTPException(422, "invalid_feedback_citation_indexes")
    return request.app.state.feedback_store.activate(
        authorized=authorized, reviewer_key=reviewer_key, key=key, digest=digest, terminal=terminal,
        attestations=attestations, original=body.original_response.model_dump(mode="json"),
        ideal=body.ideal_final_output.model_dump(mode="json", exclude_none=True),
        feedback=body.feedback, expected_version=body.expected_version,
    )
