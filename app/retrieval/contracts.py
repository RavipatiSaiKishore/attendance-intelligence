"""Internal contracts for authorized retrieval and citation-backed evidence."""

from collections.abc import Collection
from dataclasses import dataclass
from typing import Literal

from pydantic import BaseModel, ConfigDict, PrivateAttr

from app.domain.models import AttendanceStatus, RequestContext, RouteName

RetrievalSource = Literal["structured", "keyword", "vector"]
RetrievalMode = Literal["structured", "document", "hybrid"]
EvidenceOutcome = Literal["answered", "unavailable"]
LegOutcome = Literal["not_run", "answered", "unavailable"]
Reason = Literal[
    "unsupported_question",
    "empty_scope",
    "no_structured_evidence",
    "no_document_evidence",
    "document_search_unavailable",
    "invalid_question_date",
    "missing_question_date",
    "unsupported_constraint",
    "conflicting_dates",
    "question_too_long",
    "too_many_subjects",
    "ambiguous_employee",
    "unresolved_employee",
    "missing_employee",
    "corpus_changed",
    "conflicting_evidence",
    "insufficient_relevance",
    "incomplete_coverage",
    "evidence_budget",
    "partial_evidence",
    "metadata_unavailable",
    "keyword_unavailable",
]


class Citation(BaseModel):
    source_file: str
    source_page_or_row: str
    employee_id: str
    attendance_date: str
    _source_identity: tuple[str, int | None] | None = PrivateAttr(default=None)

    _source_row: tuple[int | None, str | None] = PrivateAttr(default=(None, None))

    def with_source(
        self, document_id: str, version: int | None, *, record_id: int | None = None, chunk_id: str | None = None,
    ) -> "Citation":
        self._source_identity = (document_id, version)
        self._source_row = (record_id, chunk_id)
        return self

    @property
    def source_identity(self) -> tuple[str, int | None] | None:
        return self._source_identity

    @property
    def source_row(self) -> tuple[int | None, str | None]:
        return self._source_row


class RetrievalScope(RequestContext):
    model_config = ConfigDict(frozen=True)


@dataclass(frozen=True)
class RetrievalRequest:
    request_id: str
    scope: RetrievalScope
    permitted_entities: frozenset[str]
    question: str
    route: RouteName
    on_date: str | None = None
    entity_filter: str | None = None
    semantic_question: str | None = None
    rewrite_reason: str = "not_needed"
    rewrite_attempted: bool = False

    @property
    def effective_entities(self) -> frozenset[str]:
        if self.entity_filter is None:
            return self.permitted_entities
        return self.permitted_entities & {self.entity_filter}


@dataclass(frozen=True)
class EvidenceEntry:
    citation_id: str
    document_id: str
    document_version: int | None
    record_id: int | None
    chunk_id: str | None
    source_file: str
    source_page_or_row: str
    employee_id: str | None
    attendance_date: str | None
    status: AttendanceStatus | None = None
    department: str | None = None
    check_in: str | None = None
    check_out: str | None = None
    total_hours: float | None = None
    entity_id: str | None = None
    employee_name: str | None = None
    retrieval_sources: tuple[RetrievalSource, ...] = ()


@dataclass(frozen=True)
class EvidencePack:
    entries: tuple[EvidenceEntry, ...] = ()
    json_data: str = "[]"
    request_id: str | None = None

    @property
    def citation_ids(self) -> frozenset[str]:
        return frozenset(entry.citation_id for entry in self.entries)

    def permits_citations(self, cited_ids: Collection[str]) -> bool:
        return (
            not isinstance(cited_ids, (str, bytes))
            and bool(cited_ids)
            and self.citation_ids.issuperset(cited_ids)
        )


EvidenceField = Literal["status", "department", "employee_name", "check_in", "check_out", "total_hours"]


@dataclass(frozen=True)
class DocumentCoverage:
    fields: tuple[EvidenceField, ...]
    employees: tuple[str, ...]
    statuses: tuple[AttendanceStatus, ...]
    window: tuple[str, str] | None
    citation_ids: tuple[str, ...] = ()


@dataclass(frozen=True)
class StructuredFacts:
    present_employee_ids: tuple[str, ...] = ()
    departments: tuple[str, ...] = ()
    attended: int | None = None
    expected_days: int | None = None


@dataclass(frozen=True)
class RetrievalResult:
    request: RetrievalRequest
    retrieval_mode: RetrievalMode
    outcome: EvidenceOutcome
    answer: str
    confidence: float
    citations: tuple[Citation, ...] = ()
    facts: StructuredFacts = StructuredFacts()
    evidence_pack: EvidencePack = EvidencePack()
    generation_allowed: bool = False
    document_coverage: DocumentCoverage | None = None
    document_revision: str | None = None
    structured_answer: str | None = None
    structured_citations: tuple[Citation, ...] = ()
    structured_outcome: LegOutcome = "not_run"
    document_outcome: LegOutcome = "not_run"
    reasons: tuple[Reason, ...] = ()
    stage_ms: tuple[tuple[str, float], ...] = ()
    structured_evidence: tuple[EvidenceEntry, ...] = ()

    @property
    def packed_evidence(self) -> tuple[EvidenceEntry, ...]:
        return self.evidence_pack.entries
