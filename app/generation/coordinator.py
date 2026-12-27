"""Deadline, failover, and health policy for request-local provider work."""

from collections.abc import Callable
from concurrent.futures import Future, TimeoutError as WaitTimeout
from dataclasses import dataclass, replace
from threading import Lock, Thread
from time import monotonic
from typing import Literal

from app.generation.contracts import (
    DEFAULT_PROMPT_VERSION, MAX_PROVIDER_OUTPUT_BYTES, GenerationProvider,
    ProviderRateLimited, ProviderRequest, ProviderResponse, ProviderSkipped, ProviderUnavailable,
    TimedGenerationProvider, TransientProviderFailure,
)
from app.generation.prompt import system_template
from app.retrieval import telemetry

AttemptState = Literal["ready", "unavailable", "rate_limited", "rejected", "busy", "deadline"]
HealthState = Literal["not_checked", "ready", "unavailable", "rate_limited", "rejected"]


@dataclass(frozen=True)
class ProviderTarget:
    provider: GenerationProvider
    timeout: float
    kind: Literal["ollama", "injected", "groq"]
    display_name: Literal["local-model", "test-provider", "qwen/qwen3.8-27b"]
    model_ref: str | None = None


@dataclass(frozen=True)
class ProviderAttempt:
    slot: Literal["primary", "secondary"]
    kind: Literal["ollama", "injected", "groq"]
    model_ref: str | None
    status: Literal["ready", "unavailable", "rate_limited", "rejected", "busy", "deadline", "cooldown", "timeout", "error"]
    dispatched: bool
    elapsed_ms: float = 0
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    failure_code: str | None = None


@dataclass
class _Slot:
    target: ProviderTarget
    health: HealthState = "not_checked"
    retry_at: float = 0
    attempt: int = 0
    reported: int = 0


class GenerationCoordinator:
    """Bound waiting and active work independently, including abandoned attempts."""

    def __init__(
        self,
        primary: ProviderTarget | None,
        secondary: ProviderTarget | None = None,
        *,
        deadline_seconds: float = 8,
        max_concurrency: int = 4,
        output_bytes: int = MAX_PROVIDER_OUTPUT_BYTES,
        prompt_version: str = DEFAULT_PROMPT_VERSION,
        cooldown_seconds: float = 10,
    ) -> None:
        system_template(prompt_version)
        if secondary is not None and primary is None:
            raise ValueError("A secondary generation provider requires a primary provider.")
        if not 0 < deadline_seconds <= 60 or not 1 <= max_concurrency <= 32:
            raise ValueError("Invalid generation deadline or concurrency limit.")
        if not 1 <= output_bytes <= MAX_PROVIDER_OUTPUT_BYTES or not 0 <= cooldown_seconds <= 60:
            raise ValueError("Invalid generation output limit or provider cooldown.")
        for target in (primary, secondary):
            if target is not None and not 0 < target.timeout <= 60:
                raise ValueError("Invalid generation attempt timeout.")
        self._primary = _Slot(primary) if primary is not None else None
        self._secondary = _Slot(secondary) if secondary is not None else None
        self._deadline_seconds = deadline_seconds
        self._max_concurrency = max_concurrency
        self._output_bytes = output_bytes
        self._prompt_version = prompt_version
        self._cooldown_seconds = cooldown_seconds
        self._active = 0
        self._lock = Lock()

    @property
    def enabled(self) -> bool:
        return self._primary is not None

    @property
    def requires_subject_aliases(self) -> bool:
        return any(slot is not None and slot.target.kind == "groq" for slot in (self._primary, self._secondary))

    @property
    def prompt_version(self) -> str:
        return self._prompt_version

    def deadline(self) -> float:
        return monotonic() + telemetry.remaining(self._deadline_seconds)

    def configured_targets(self) -> list[dict[str, str | None]]:
        return [
            {"slot": name, "kind": slot.target.kind, "model_ref": slot.target.model_ref}
            for name, slot in (("primary", self._primary), ("secondary", self._secondary))
            if slot is not None
        ]

    def diagnostics(self) -> dict[str, str]:
        with self._lock:
            result = {"model_provider": "not_configured" if self._primary is None else self._primary.health}
            if self._primary is not None:
                result.update({
                    "model_provider_kind": self._primary.target.kind,
                    "model_display_name": self._primary.target.display_name,
                    "model_prompt_version": self._prompt_version,
                    "model_in_flight": str(self._active),
                })
            if self._secondary is not None:
                result.update({
                    "secondary_model_provider": self._secondary.health,
                    "secondary_model_provider_kind": self._secondary.target.kind,
                    "secondary_model_display_name": self._secondary.target.display_name,
                })
            return result

    def invoke(
        self, request: ProviderRequest, *, deadline: float,
        observe: Callable[[ProviderAttempt], None] | None = None,
        can_dispatch: Callable[[], bool] | None = None,
    ) -> ProviderResponse | None:
        if self._primary is None or (can_dispatch is not None and not can_dispatch()):
            return None
        request = replace(request, prompt_version=self._prompt_version)
        state, response = self._attempt(self._primary, "primary", request, deadline=deadline, observe=observe)
        if self._secondary is not None and state in {"unavailable", "rate_limited"} and monotonic() < deadline:
            if can_dispatch is None or can_dispatch():
                _, response = self._attempt(self._secondary, "secondary", request, deadline=deadline, observe=observe)
        return response

    def _attempt(
        self, slot: _Slot, name: Literal["primary", "secondary"], request: ProviderRequest, *,
        deadline: float, observe: Callable[[ProviderAttempt], None] | None,
    ) -> tuple[AttemptState, ProviderResponse | None]:
        started = monotonic()

        def record(status, dispatched: bool, response=None, failure_code=None) -> None:
            if observe is not None:
                observe(ProviderAttempt(name, slot.target.kind, slot.target.model_ref, status, dispatched,
                                        round((monotonic() - started) * 1000, 3),
                                        response.prompt_tokens if response else None, response.completion_tokens if response else None, failure_code))

        with self._lock:
            now = monotonic()
            if now >= deadline:
                skipped = ("deadline", "deadline")
            elif now < slot.retry_at:
                state = slot.health if slot.health in {"unavailable", "rate_limited"} else "rejected"
                skipped = (state, "cooldown")
            elif self._active >= self._max_concurrency:
                skipped = ("busy", "busy")
            else:
                skipped = None
                self._active += 1
                slot.attempt += 1
                sequence = slot.attempt

        if skipped is not None:
            state, status = skipped
            record(status, False)
            return state, None

        attempt_deadline = min(deadline, monotonic() + slot.target.timeout)
        future: Future[ProviderResponse] = Future()
        worker = Thread(
            target=self._run_provider, args=(slot.target, request, future, attempt_deadline),
            name="attendance-generation", daemon=True,
        )
        try:
            worker.start()
        except RuntimeError:
            self._release()
            record("busy", False)
            return "busy", None

        timed_out = False
        failure_code = None
        try:
            response = future.result(timeout=max(0.0, attempt_deadline - monotonic()))
        except WaitTimeout:
            state = "unavailable"
            timed_out = True
        except ProviderSkipped as exc:
            record(exc.reason, False)
            return ("rate_limited" if exc.reason == "cooldown" else exc.reason), None
        except ProviderRateLimited as exc:
            state = "rate_limited"
            failure_code = exc.code
        except TransientProviderFailure as exc:
            state = "unavailable"
            failure_code = exc.code
        except ProviderUnavailable as exc:
            state = "rejected"
            failure_code = exc.code
        except Exception:
            record("error", True)
            raise
        else:
            if monotonic() < attempt_deadline:
                self._report(slot, sequence, "ready")
                record("ready", True, response)
                return "ready", response
            state = "unavailable"
            timed_out = True
        self._report(slot, sequence, state)
        record("timeout" if timed_out else state, True, failure_code="deadline" if timed_out else failure_code)
        return state, None

    def _run_provider(
        self, target: ProviderTarget, request: ProviderRequest, future: Future[ProviderResponse],
        deadline: float,
    ) -> None:
        response = None
        failure = None
        try:
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise ProviderSkipped("deadline")
            if isinstance(target.provider, TimedGenerationProvider):
                response = target.provider.generate_with_timeout(request, timeout=remaining)
            else:
                response = target.provider.generate(request)
            if not isinstance(response, ProviderResponse) or len(response.text.encode("utf-8")) > self._output_bytes:
                raise ProviderUnavailable("Provider output failed the transport contract.")
        except (TimeoutError, ConnectionError):
            failure = TransientProviderFailure("Provider transport unavailable.")
        except BaseException as exc:
            # Publish programming errors to the waiting request without logging raw output.
            failure = exc
        finally:
            self._release()
        if failure is not None:
            future.set_exception(failure)
        else:
            future.set_result(response)

    def _release(self) -> None:
        with self._lock:
            self._active -= 1

    def _report(self, slot: _Slot, sequence: int, state: HealthState) -> None:
        with self._lock:
            if sequence >= slot.reported:
                slot.reported = sequence
                slot.health = state
                slot.retry_at = 0 if state == "ready" else monotonic() + self._cooldown_seconds
