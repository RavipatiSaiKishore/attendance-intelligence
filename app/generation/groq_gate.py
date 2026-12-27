"""Process-local quota and concurrency gate shared by all Groq chat calls."""

from threading import BoundedSemaphore, Lock
from time import monotonic

_slots = BoundedSemaphore(2)
_lock = Lock()
_retry_at = 0.0


def acquire() -> str | None:
    with _lock:
        if monotonic() < _retry_at:
            return "provider_cooldown"
        if not _slots.acquire(blocking=False):
            return "provider_busy"
    return None


def release() -> None:
    _slots.release()


def rate_limited(retry_after: str) -> None:
    global _retry_at
    # A provider-specified longer delay is respected; no retry is issued here.
    wait = int(retry_after) if retry_after.isdecimal() and len(retry_after) <= 9 else 15
    with _lock:
        _retry_at = max(_retry_at, monotonic() + wait)
