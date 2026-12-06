"""Demo keys identify a caller. Submitted scope cannot widen that caller."""

import pytest

from app.auth.context import AccessDenied, build_request_context
from app.auth.keys import build_registry

TENANT_A_KEY = "test-only-tenant-a-key"
TENANT_B_KEY = "test-only-tenant-b-key"


def registry():
    return build_registry(TENANT_A_KEY, TENANT_B_KEY)


def fields(**overrides: str | None) -> dict[str, str | None]:
    values: dict[str, str | None] = {
        "api_key": TENANT_A_KEY,
        "product_id": "attendance_intelligence",
        "tenant_id": "tenant_a",
        "entity_id": "ENT-ENG",
        "module": "attendance",
        "role": "hr_admin",
        "classification": "internal",
    }
    values.update(overrides)
    return values


def test_known_key_returns_caller_without_exposing_the_secret() -> None:
    caller = registry().authenticate(TENANT_A_KEY)

    assert caller is not None
    assert caller.key_id == "tenant-a-demo"
    assert caller.tenant_id == "tenant_a"
    assert caller.entity_ids == frozenset({"ENT-ENG", "ENT-FIN", "ENT-HR", "ENT-FAC", "ENT-REC"})
    assert TENANT_A_KEY not in repr(caller)
    assert TENANT_A_KEY not in str(caller)


def test_unknown_or_blank_key_returns_none() -> None:
    keys = registry()

    assert keys.authenticate(None) is None
    assert keys.authenticate("   ") is None
    assert keys.authenticate("not-a-demo-key") is None


def test_matching_scope_builds_context() -> None:
    context = build_request_context(registry(), fields(entity_id="ENT-FIN"))

    assert context.tenant_id == "tenant_a"
    assert context.entity_id == "ENT-FIN"
    assert context.module == "attendance"
    assert context.role == "hr_admin"


def test_tenant_a_key_cannot_claim_tenant_b_or_sales() -> None:
    keys = registry()

    with pytest.raises(AccessDenied) as tenant_error:
        build_request_context(keys, fields(tenant_id="tenant_b"))
    with pytest.raises(AccessDenied) as entity_error:
        build_request_context(keys, fields(entity_id="ENT-SALES"))

    assert tenant_error.value.reason == "tenant_mismatch"
    assert entity_error.value.reason == "entity_not_allowed"
    assert TENANT_A_KEY not in str(tenant_error.value)
    assert TENANT_B_KEY not in str(entity_error.value)


def test_unknown_key_is_rejected_without_echoing_it() -> None:
    presented = "wrong-demo-key"
    with pytest.raises(AccessDenied) as error:
        build_request_context(registry(), fields(api_key=presented))

    assert error.value.reason == "unknown_key"
    assert presented not in str(error.value)


def test_missing_key_does_not_build_context() -> None:
    with pytest.raises(AccessDenied) as error:
        build_request_context(registry(), fields(api_key=None))

    assert error.value.reason == "missing_key"


def test_missing_module_and_wrong_module_are_rejected() -> None:
    keys = registry()

    with pytest.raises(AccessDenied) as missing:
        build_request_context(keys, fields(module=None))
    with pytest.raises(AccessDenied) as wrong:
        build_request_context(keys, fields(module="payroll"))

    assert missing.value.reason == "missing_module"
    assert wrong.value.reason == "module_not_allowed"


def test_tenant_b_key_is_limited_to_sales() -> None:
    context = build_request_context(
        registry(),
        fields(api_key=TENANT_B_KEY, tenant_id="tenant_b", entity_id="ENT-SALES"),
    )

    assert context.tenant_id == "tenant_b"
    assert context.entity_id == "ENT-SALES"

    with pytest.raises(AccessDenied) as error:
        build_request_context(
            registry(),
            fields(api_key=TENANT_B_KEY, tenant_id="tenant_b", entity_id="ENT-ENG"),
        )
    assert error.value.reason == "entity_not_allowed"
