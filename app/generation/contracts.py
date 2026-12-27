"""Transport types shared by local and test providers."""

from dataclasses import dataclass
from typing import Literal, Protocol, runtime_checkable

from app.domain.models import AttendanceStatus
from app.retrieval.contracts import EvidenceField

MAX_PROVIDER_OUTPUT_BYTES = 8192
DEFAULT_PROMPT_VERSION = "attendance-v1"


class ProviderUnavailable(RuntimeError):
    """A known provider failure with no raw transport or model details."""

    def __init__(self, message: str = "", *, code: str | None = None):
        self.code = code if code in {
            "http_400", "http_401", "http_403", "http_429", "http_5xx", "http_other",
            "deadline", "transport", "response_too_large", "invalid_envelope",
        } else None
        super().__init__(message)


class TransientProviderFailure(ProviderUnavailable):
    """A transport or dependency failure that permits a configured failover."""


class ProviderRateLimited(TransientProviderFailure):
    """The provider rejected the attempt because of rate limiting."""


class ProviderSkipped(ProviderUnavailable):
    """A shared provider gate refused dispatch before an HTTP request."""

    def __init__(self, reason: Literal["busy", "cooldown", "rejected", "deadline"]):
        self.reason = reason
        super().__init__(reason)


@dataclass(frozen=True)
class GenerationTask:
    presentation: Literal["source_reference", "attendance_fields"]
    fields: tuple[EvidenceField, ...]
    employees: tuple[str, ...]
    statuses: tuple[AttendanceStatus, ...]
    dates: tuple[str, ...]


@dataclass(frozen=True)
class ProviderRequest:
    task: GenerationTask
    evidence_json: str
    prompt_version: str = DEFAULT_PROMPT_VERSION
    subject_aliases: tuple[tuple[str, str], ...] = ()


@dataclass(frozen=True)
class ProviderResponse:
    """Bounded, untrusted provider text. The boundary grants no validation status."""

    text: str
    prompt_tokens: int | None = None
    completion_tokens: int | None = None

    def __post_init__(self) -> None:
        if not isinstance(self.text, str) or not self.text.strip():
            raise ProviderUnavailable("Provider returned no output.")
        try:
            size = len(self.text.encode("utf-8"))
        except UnicodeEncodeError:
            raise ProviderUnavailable("Provider returned invalid text.") from None
        if size > MAX_PROVIDER_OUTPUT_BYTES:
            raise ProviderUnavailable("Provider output exceeds the limit.")


class GenerationProvider(Protocol):
    def generate(self, request: ProviderRequest) -> ProviderResponse: ...


@runtime_checkable
class TimedGenerationProvider(Protocol):
    def generate_with_timeout(self, request: ProviderRequest, *, timeout: float) -> ProviderResponse: ...
