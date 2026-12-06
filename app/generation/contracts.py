"""Transport types shared by local and test providers."""

from dataclasses import dataclass
from typing import Literal, Protocol, runtime_checkable

from app.domain.models import AttendanceStatus
from app.retrieval.contracts import EvidenceField

MAX_PROVIDER_OUTPUT_BYTES = 8192
DEFAULT_PROMPT_VERSION = "attendance-v1"


class ProviderUnavailable(RuntimeError):
    """A known provider failure with no raw transport or model details."""


class TransientProviderFailure(ProviderUnavailable):
    """A transport or dependency failure that permits a configured failover."""


class ProviderRateLimited(TransientProviderFailure):
    """The provider rejected the attempt because of rate limiting."""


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


@dataclass(frozen=True)
class ProviderResponse:
    """Bounded, untrusted provider text. The boundary grants no validation status."""

    text: str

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
