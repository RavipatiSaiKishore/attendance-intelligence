"""Parse untrusted claims and bind every claim to the approved request evidence."""

import json
import math
import re
from dataclasses import dataclass
from typing import Annotated, Literal, get_args

from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from app.domain.models import AttendanceStatus
from app.generation.contracts import MAX_PROVIDER_OUTPUT_BYTES, ProviderRequest, ProviderResponse
from app.retrieval import limits
from app.retrieval.contracts import EvidenceEntry, EvidenceField, RetrievalResult
from app.retrieval.evidence import valid_day

CitationId = Annotated[str, StringConstraints(pattern=r"^[1-9][0-9]?$")]
Label = Annotated[str, StringConstraints(min_length=1, max_length=120)]
Day = Annotated[str, StringConstraints(min_length=10, max_length=10)]
Clock = Annotated[str, StringConstraints(min_length=5, max_length=8)]


class _StrictModel(BaseModel):
    model_config = ConfigDict(strict=True, extra="forbid")


class _Envelope(_StrictModel):
    outcome: Literal["answered", "abstain"]
    claims: list[object] = Field(max_length=limits.MAX_PACKED_ENTRIES)


class _SourceClaim(_StrictModel):
    citation_ids: list[CitationId] = Field(min_length=1, max_length=limits.MAX_PACKED_ENTRIES)


class _Facts(_StrictModel):
    employee_id: Label
    attendance_date: Day
    status: AttendanceStatus | None = None
    department: Label | None = None
    employee_name: Label | None = None
    check_in: Clock | None = None
    check_out: Clock | None = None
    total_hours: int | float | None = None


class _FieldClaim(_SourceClaim):
    facts: _Facts


@dataclass(frozen=True)
class VerifiedPresentation:
    entries: tuple[EvidenceEntry, ...]


def _unique_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate JSON key.")
        result[key] = value
    return result


def _reject_constant(_value: str):
    raise ValueError("Nonfinite JSON constant.")


VALIDATION_VERSION = "claims-v3"
ValidationReason = Literal[
    "not_attempted", "no_output", "accepted", "abstained", "invalid_schema",
    "unknown_citation", "unsupported_claim", "incomplete_coverage",
]


@dataclass(frozen=True)
class ValidationDecision:
    reason: ValidationReason
    presentation: VerifiedPresentation | None = None


def check_response(
    response: ProviderResponse, issued: ProviderRequest, result: RetrievalResult,
) -> ValidationDecision:
    if issued.task.presentation not in {"source_reference", "attendance_fields"}:
        return ValidationDecision("invalid_schema")
    if (
        bool(issued.task.fields) != (issued.task.presentation == "attendance_fields")
        or not set(issued.task.fields).issubset(get_args(EvidenceField))
    ):
        return ValidationDecision("invalid_schema")
    try:
        encoded = response.text.encode("utf-8")
        if len(encoded) > MAX_PROVIDER_OUTPUT_BYTES:
            return ValidationDecision("invalid_schema")
        envelope = _Envelope.model_validate(json.loads(
            encoded, object_pairs_hook=_unique_keys, parse_constant=_reject_constant,
        ))
        if envelope.outcome == "abstain":
            return ValidationDecision("invalid_schema" if envelope.claims else "abstained")
        if not envelope.claims:
            return ValidationDecision("invalid_schema")
        claim_type = _FieldClaim if issued.task.presentation == "attendance_fields" else _SourceClaim
        claims = [claim_type.model_validate(item) for item in envelope.claims]
    except (ValueError, RecursionError):
        return ValidationDecision("invalid_schema")

    # Only document IDs sent to this invocation may ground provider claims.
    approved = {item["citation_id"]: item["facts"] for item in json.loads(issued.evidence_json)}
    sources = {entry.citation_id: entry for entry in result.evidence_pack.entries}
    coverage = result.document_coverage
    if (
        coverage is None
        or result.evidence_pack.request_id != result.request.request_id
        or tuple(approved) != coverage.citation_ids
    ):
        return ValidationDecision("unknown_citation")
    aliases = dict(issued.subject_aliases)
    if issued.subject_aliases and (len(aliases) != len(issued.subject_aliases) or set(aliases) != set(approved)):
        return ValidationDecision("unsupported_claim")
    subjects = {}
    for citation_id, values in approved.items():
        entry = sources.get(citation_id)
        if entry is None:
            return ValidationDecision("unsupported_claim")
        expected = {
            "employee_id": entry.employee_id,
            "attendance_date": entry.attendance_date,
            **{field: getattr(entry, field) for field in issued.task.fields},
        }
        if aliases:
            alias = aliases[citation_id]
            identity = (entry.entity_id, entry.employee_id)
            if not re.fullmatch(r"S\d{3}", alias) or subjects.setdefault(identity, alias) != alias:
                return ValidationDecision("unsupported_claim")
            expected["employee_id"] = alias
            if "employee_name" in expected:
                expected["employee_name"] = alias
        if values != expected:
            return ValidationDecision("unsupported_claim")
    if aliases and len(set(subjects.values())) != len(subjects):
        return ValidationDecision("unsupported_claim")
    entries: dict[str, EvidenceEntry] = {}
    for claim in claims:
        if not set(claim.citation_ids).issubset(approved) or not result.evidence_pack.permits_citations(claim.citation_ids):
            return ValidationDecision("unknown_citation")
        cited = [sources[citation_id] for citation_id in claim.citation_ids]
        if isinstance(claim, _FieldClaim):
            facts = claim.facts.model_dump(exclude_unset=True)
            if not valid_day(claim.facts.attendance_date) or any(
                isinstance(value, float) and not math.isfinite(value) for value in facts.values()
            ):
                return ValidationDecision("unsupported_claim")
            if len({entry.entity_id for entry in cited}) != 1 or any(
                facts != approved[citation_id] for citation_id in claim.citation_ids
            ):
                return ValidationDecision("unsupported_claim")
        for entry in cited:
            entries.setdefault(entry.citation_id, entry)
    # Preserve each approved combination of subject, day and requested values.
    # An equivalent row can support coverage without forcing redundant citations.
    required = {(sources[citation_id].entity_id, tuple(facts.items())) for citation_id, facts in approved.items()}
    covered = {(sources[citation_id].entity_id, tuple(approved[citation_id].items())) for citation_id in entries}
    if required != covered:
        return ValidationDecision("incomplete_coverage")
    return ValidationDecision("accepted", VerifiedPresentation(tuple(entries.values())))



def validate_response(
    response: ProviderResponse, issued: ProviderRequest, result: RetrievalResult,
) -> VerifiedPresentation | None:
    return check_response(response, issued, result).presentation
