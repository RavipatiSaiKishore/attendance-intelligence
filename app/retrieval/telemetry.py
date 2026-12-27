"""Request-local operational metadata and cooperative deadline for optional work."""

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from time import monotonic


@dataclass
class QueryTrace:
    budget_seconds: float
    started: float = field(default_factory=monotonic)
    counts: dict[str, int] = field(default_factory=dict)
    durations: dict[str, float] = field(default_factory=dict)
    outcomes: dict[str, str] = field(default_factory=dict)
    usage: dict[str, int] = field(default_factory=dict)
    failed_vector_searches: dict[str, str] = field(default_factory=dict)

    @property
    def optional_deadline(self) -> float:
        return self.started + self.budget_seconds - min(15, self.budget_seconds / 3)

    def snapshot(self) -> dict:
        return {"budget_seconds": self.budget_seconds,
                "elapsed_ms": round((monotonic() - self.started) * 1000, 3),
                "counts": dict(self.counts), "durations_ms": dict(self.durations),
                "outcomes": dict(self.outcomes), "token_usage": dict(self.usage)}


_current: ContextVar[QueryTrace | None] = ContextVar("query_trace", default=None)


@contextmanager
def query_trace(budget_seconds: float):
    trace = QueryTrace(budget_seconds)
    token = _current.set(trace)
    try:
        yield trace
    finally:
        _current.reset(token)


def snapshot() -> dict:
    trace = _current.get()
    return trace.snapshot() if trace else {}


def remaining(limit: float) -> float:
    trace = _current.get()
    return min(limit, max(0, trace.optional_deadline - monotonic())) if trace else limit


def count(name: str, value: int = 1) -> None:
    trace = _current.get()
    if trace:
        trace.counts[name] = trace.counts.get(name, 0) + value


def outcome(name: str, status: str) -> None:
    trace = _current.get()
    if trace:
        trace.outcomes[name] = status


@contextmanager
def timed(name: str):
    started = monotonic()
    try:
        yield
    finally:
        trace = _current.get()
        if trace:
            trace.durations[name] = round(trace.durations.get(name, 0) + (monotonic() - started) * 1000, 3)


def vector_failure(key: str, reason: str | None = None) -> str | None:
    trace = _current.get()
    if trace is None:
        return None
    if reason is not None:
        trace.failed_vector_searches[key] = reason
    return trace.failed_vector_searches.get(key)


def token_usage(provider: str, usage: object) -> None:
    trace = _current.get()
    if trace and isinstance(usage, dict):
        for field in ("prompt_tokens", "completion_tokens", "total_tokens"):
            value = usage.get(field)
            if type(value) is int and 0 <= value <= 10_000_000:
                key = f"{provider}_{field}"
                trace.usage[key] = trace.usage.get(key, 0) + value
