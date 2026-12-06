"""Deadline, admission control and failover tests without provider network calls."""

from threading import Event
from time import monotonic, sleep

import pytest

from app.generation.contracts import (
    DEFAULT_PROMPT_VERSION, GenerationTask, ProviderRateLimited, ProviderRequest,
    ProviderResponse, ProviderUnavailable, TransientProviderFailure,
)
from app.generation.coordinator import GenerationCoordinator, ProviderTarget

REQUEST = ProviderRequest(
    GenerationTask("source_reference", (), ("E002",), (), ("2026-03-12",)), "[]",
)


class Spy:
    def __init__(self, *, error=None, text="answer"):
        self.error = error
        self.text = text
        self.calls = []
        self.timeouts = []

    def generate_with_timeout(self, request, *, timeout):
        self.timeouts.append(timeout)
        return self.generate(request)

    def generate(self, request):
        self.calls.append(request)
        if self.error is not None:
            raise self.error
        return ProviderResponse(self.text)


def target(spy, timeout=2):
    return ProviderTarget(spy, timeout, "injected", "test-provider")


@pytest.mark.parametrize(("failure", "status"), [
    (TransientProviderFailure("transport"), "unavailable"),
    (ProviderRateLimited("quota"), "rate_limited"),
    (TimeoutError("timeout"), "unavailable"),
])
def test_transient_failure_reuses_same_projection_and_remaining_budget(failure, status):
    primary = Spy(error=failure)
    secondary = Spy()
    coordinator = GenerationCoordinator(target(primary), target(secondary), deadline_seconds=0.75, max_concurrency=1)

    assert coordinator.invoke(REQUEST, deadline=coordinator.deadline()) == ProviderResponse("answer")
    assert primary.calls == secondary.calls == [REQUEST]
    assert primary.calls[0] is secondary.calls[0]
    assert 0 < secondary.timeouts[0] <= primary.timeouts[0] <= 0.75
    health = coordinator.diagnostics()
    assert health["model_provider"] == status
    assert health["secondary_model_provider"] == "ready"
    assert health["model_prompt_version"] == DEFAULT_PROMPT_VERSION


def test_ready_primary_uses_one_attempt_and_expired_deadline_uses_none():
    primary, secondary = Spy(), Spy()
    coordinator = GenerationCoordinator(target(primary), target(secondary))
    assert coordinator.invoke(REQUEST, deadline=monotonic() - 1) is None
    assert primary.calls == []
    assert coordinator.invoke(REQUEST, deadline=coordinator.deadline()) == ProviderResponse("answer")
    assert primary.calls == [REQUEST]
    assert secondary.calls == []


def test_permanent_failure_and_configured_utf8_output_limit_do_not_fail_over():
    secondary = Spy()
    for primary in (Spy(error=ProviderUnavailable("private response")), Spy(text="\u00e9" * 3)):
        coordinator = GenerationCoordinator(target(primary), target(secondary), output_bytes=5)
        assert coordinator.invoke(REQUEST, deadline=coordinator.deadline()) is None
        assert coordinator.diagnostics()["model_provider"] == "rejected"
        assert primary.calls == [REQUEST]
    assert secondary.calls == []


def test_cooldown_skips_unavailable_primary_before_retrying():
    primary, secondary = Spy(error=TransientProviderFailure("down")), Spy()
    coordinator = GenerationCoordinator(target(primary), target(secondary), cooldown_seconds=10)

    coordinator.invoke(REQUEST, deadline=coordinator.deadline())
    coordinator.invoke(REQUEST, deadline=coordinator.deadline())
    assert primary.calls == [REQUEST]
    assert secondary.calls == [REQUEST, REQUEST]


def test_deadline_returns_before_blocking_provider_finishes_and_retains_slot():
    entered = Event()
    release = Event()

    class Blocking:
        def generate(self, request):
            entered.set()
            release.wait(3)
            return ProviderResponse("late")

    secondary = Spy()
    coordinator = GenerationCoordinator(
        target(Blocking()), target(secondary), deadline_seconds=0.15, max_concurrency=1, cooldown_seconds=0,
    )
    try:
        started = monotonic()
        assert coordinator.invoke(REQUEST, deadline=coordinator.deadline()) is None
        assert monotonic() - started < 0.9
        assert entered.is_set()
        assert coordinator.diagnostics()["model_in_flight"] == "1"
        assert coordinator.invoke(REQUEST, deadline=coordinator.deadline()) is None
        assert secondary.calls == []
    finally:
        release.set()

    until = monotonic() + 1
    while coordinator.diagnostics()["model_in_flight"] != "0" and monotonic() < until:
        sleep(0.005)
    assert coordinator.diagnostics()["model_in_flight"] == "0"
    assert coordinator.diagnostics()["model_provider"] == "unavailable"


def test_attempt_timeout_can_fail_over_when_total_budget_and_capacity_remain():
    entered = Event()
    release = Event()

    class Blocking:
        def generate(self, request):
            entered.set()
            release.wait(3)
            return ProviderResponse("late primary")

    secondary = Spy(text="secondary")
    coordinator = GenerationCoordinator(target(Blocking(), timeout=0.12), target(secondary), deadline_seconds=1)
    try:
        assert coordinator.invoke(REQUEST, deadline=coordinator.deadline()) == ProviderResponse("secondary")
        assert entered.is_set()
        assert secondary.calls == [REQUEST]
        assert coordinator.diagnostics()["model_in_flight"] == "1"
    finally:
        release.set()


def test_startup_rejects_unknown_prompt_version_and_orphan_secondary():
    with pytest.raises(ValueError, match="GENERATION_PROMPT_VERSION"):
        GenerationCoordinator(target(Spy()), prompt_version="arbitrary")
    with pytest.raises(ValueError, match="requires a primary"):
        GenerationCoordinator(None, target(Spy()))
