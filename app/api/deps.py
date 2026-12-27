"""Resolve the caller before a protected route runs."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated

from fastapi import HTTPException, Request, Security
from fastapi.security import APIKeyHeader
from starlette.datastructures import UploadFile

from app.auth.context import AccessDenied, build_request_context
from app.auth.keys import KeyRegistry
from app.domain.models import RequestContext

SCOPE_FIELDS = ("product_id", "tenant_id", "entity_id", "module", "role", "classification")
UNAUTHORIZED = {"missing_key", "unknown_key"}
API_KEY_HEADER = APIKeyHeader(
    name="X-API-Key",
    scheme_name="ApiKey",
    auto_error=False,
    description="Local demo key. The raw key is not logged and is not returned.",
)
PROTECTED_RESPONSES = {
    401: {"description": "The API key is missing or unknown."},
    403: {"description": "The scope does not match the key, or the filter entity is not allowed."},
}


@dataclass(frozen=True)
class AuthorizedCall:
    context: RequestContext
    key_id: str
    request_id: str
    entity_ids: frozenset[str]
    feedback_reviewer_id: str | None = None


async def require_context(
    request: Request,
    api_key: Annotated[str | None, Security(API_KEY_HEADER)] = None,
) -> AuthorizedCall:
    registry: KeyRegistry = request.app.state.registry
    caller = registry.authenticate(api_key)
    if caller is None:
        raise HTTPException(status_code=401, detail="missing_key" if not api_key or not api_key.strip() else "unknown_key")
    fields = {"api_key": api_key}
    form_values = await _form_values(request)
    body_values = await _json_values(request)
    for name in SCOPE_FIELDS:
        fields[name] = _pick(form_values.get(name), _text(body_values.get(name)), request.headers.get(name))
    try:
        context = build_request_context(registry, fields)
    except AccessDenied as denied:
        status_code = 401 if denied.reason in UNAUTHORIZED else 403
        raise HTTPException(status_code=status_code, detail=denied.reason) from denied
    return AuthorizedCall(
        context=context,
        key_id=caller.key_id,
        request_id=getattr(request.state, "request_id", ""),
        entity_ids=caller.entity_ids,
        feedback_reviewer_id=caller.feedback_reviewer_id,
    )


async def _form_values(request: Request) -> dict[str, object]:
    content_type = request.headers.get("content-type", "")
    if "multipart/form-data" not in content_type and "application/x-www-form-urlencoded" not in content_type:
        return {}
    form = await request.form()
    return {name: form.get(name) for name in SCOPE_FIELDS}


async def _json_values(request: Request) -> dict[str, object]:
    content_type = request.headers.get("content-type", "").lower()
    if "application/json" not in content_type:
        return {}
    try:
        payload = await request.json()
    except Exception:
        return {}
    if not isinstance(payload, dict):
        return {}
    return payload


def _pick(form_value: object, body_value: str | None, header_value: str | None) -> str | None:
    if isinstance(form_value, str) and form_value.strip():
        return form_value
    if body_value is not None:
        return body_value
    if isinstance(form_value, UploadFile):
        return None
    return header_value


def _text(value: object) -> str | None:
    if not isinstance(value, str):
        return None
    stripped = value.strip()
    return stripped or None
