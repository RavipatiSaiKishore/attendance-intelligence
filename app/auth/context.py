"""Build a RequestContext from a demo key and the caller's scope fields.

The key chooses the allowed product, tenant, role, entities, and classification.
Submitted fields must match that scope. They cannot move the call to another tenant.
"""

from __future__ import annotations

from collections.abc import Mapping

from app.auth.keys import Caller, KeyRegistry
from app.domain.models import RequestContext

ALLOWED_MODULE = "attendance"


class AccessDenied(Exception):
    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


def build_request_context(
    registry: KeyRegistry,
    fields: Mapping[str, str | None],
) -> RequestContext:
    presented = _text(fields.get("api_key"))
    if presented is None:
        raise AccessDenied("missing_key")
    caller = registry.authenticate(presented)
    if caller is None:
        raise AccessDenied("unknown_key")
    scope = _require_scope(fields)
    _require_match(caller, scope)
    return RequestContext(
        product_id=scope["product_id"],
        tenant_id=caller.tenant_id,
        entity_id=scope["entity_id"],
        module=scope["module"],
        role=scope["role"],
        classification=scope["classification"],
    )


def _require_scope(fields: Mapping[str, str | None]) -> dict[str, str]:
    required = ("product_id", "tenant_id", "entity_id", "module", "role", "classification")
    scope: dict[str, str] = {}
    for name in required:
        value = _text(fields.get(name))
        if value is None:
            raise AccessDenied(f"missing_{name}")
        scope[name] = value
    return scope


def _require_match(caller: Caller, scope: dict[str, str]) -> None:
    if scope["product_id"] != caller.product_id:
        raise AccessDenied("product_mismatch")
    if scope["tenant_id"] != caller.tenant_id:
        raise AccessDenied("tenant_mismatch")
    if scope["role"] != caller.role:
        raise AccessDenied("role_mismatch")
    if scope["classification"] != caller.classification:
        raise AccessDenied("classification_mismatch")
    if scope["module"] != ALLOWED_MODULE:
        raise AccessDenied("module_not_allowed")
    if scope["entity_id"] not in caller.entity_ids:
        raise AccessDenied("entity_not_allowed")


def _text(value: str | None) -> str | None:
    if value is None:
        return None
    stripped = value.strip()
    return stripped or None
