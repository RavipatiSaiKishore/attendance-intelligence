"""Budget and project approved records into request-local JSON evidence."""

import json
import math
import re
import unicodedata
from collections.abc import Collection, Sequence
from dataclasses import replace

from app.retrieval import limits
from app.retrieval.contracts import Citation, EvidenceEntry, EvidencePack

_EMAIL = re.compile(r"[^\s@<>:/\\]+@[^\s@<>:/\\]+\.[^\s@<>:/\\]+")
_CLOCK = re.compile(r"(?:[01]\d|2[0-3]):[0-5]\d(?::[0-5]\d)?")
_LABEL = re.compile(r"[\w .&'()/\-]{1,120}", re.UNICODE)
_INSTRUCTION = re.compile(
    r"\b(?:ignore|override|disregard|system prompt|developer message|reveal|exfiltrate)\b", re.I,
)
_OPTIONAL_TIMES = ("check_in", "check_out", "total_hours")


def redact_text(value: str) -> str:
    text = "".join(" " if unicodedata.category(char).startswith("C") and char != "\n" else char for char in value)
    return _EMAIL.sub("[redacted]", text)


def _display(value: str) -> str:
    return " ".join(redact_text(value).split())


def approved_label(value: str | None) -> str | None:
    if not value:
        return None
    shown = _display(value)
    if not _LABEL.fullmatch(shown) or _INSTRUCTION.search(shown):
        return None
    return shown


def approved_clock(value: str | None) -> str | None:
    return value if value and _CLOCK.fullmatch(value) else None


def safe_citation(citation: Citation) -> Citation:
    result = Citation(
        source_file=_display(citation.source_file),
        source_page_or_row=_display(citation.source_page_or_row),
        employee_id=_display(citation.employee_id),
        attendance_date=citation.attendance_date,
    )
    identity = citation.source_identity
    record_id, chunk_id = citation.source_row
    return result.with_source(*identity, record_id=record_id, chunk_id=chunk_id) if identity else result


def packed_citation(entry: EvidenceEntry) -> Citation:
    return Citation(
        source_file=entry.source_file, source_page_or_row=entry.source_page_or_row,
        employee_id=entry.employee_id or "", attendance_date=entry.attendance_date or "",
    ).with_source(entry.document_id, entry.document_version, record_id=entry.record_id, chunk_id=entry.chunk_id)


def source_key(entry: EvidenceEntry) -> tuple:
    return entry.document_id, entry.document_version, entry.record_id, entry.chunk_id if entry.record_id is None else None


def project(entry: EvidenceEntry) -> EvidenceEntry:
    # Source strings are citation data. The generator-facing facts exclude document prose and source paths.
    return replace(
        entry,
        source_file=_display(entry.source_file),
        source_page_or_row=_display(entry.source_page_or_row),
        employee_id=approved_label(entry.employee_id),
        employee_name=approved_label(entry.employee_name),
        department=approved_label(entry.department),
        entity_id=approved_label(entry.entity_id),
        check_in=approved_clock(entry.check_in),
        check_out=approved_clock(entry.check_out),
        total_hours=(
            entry.total_hours if entry.total_hours is not None and math.isfinite(entry.total_hours) else None
        ),
    )


def serialize_evidence(entries: Sequence[EvidenceEntry]) -> str:
    return json.dumps([
        {
            "citation_id": entry.citation_id,
            "facts": {
                name: value
                for name in (
                    "employee_id", "entity_id", "employee_name", "attendance_date", "status",
                    "department", "check_in", "check_out", "total_hours",
                )
                if (value := getattr(entry, name)) is not None
            },
        } for entry in entries
    ], ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def _fits(entries: Sequence[EvidenceEntry]) -> bool:
    if len(entries) > limits.MAX_PACKED_ENTRIES or any(
        len(entry.source_file) + len(entry.source_page_or_row) > limits.MAX_PACKED_BYTES for entry in entries
    ):
        return False
    citation_data = json.dumps(
        [packed_citation(entry).model_dump() for entry in entries],
        ensure_ascii=False, separators=(",", ":"),
    )
    # Include both JSON fields and their delimiters in the byte budget.
    envelope = '{"evidence":' + serialize_evidence(entries) + ',"citations":' + citation_data + '}'
    return len(envelope.encode("utf-8", errors="replace")) <= limits.MAX_PACKED_BYTES


def has_verified_projection(pack: EvidencePack) -> bool:
    entries = pack.entries
    if (
        not entries
        or len(entries) > limits.MAX_PACKED_ENTRIES
        or len(pack.json_data.encode("utf-8", errors="surrogatepass")) > limits.MAX_PACKED_BYTES
    ):
        return False
    return (
        all(entry == project(entry) for entry in entries)
        and tuple(entry.citation_id for entry in entries) == tuple(map(str, range(1, len(entries) + 1)))
        and pack.json_data == serialize_evidence(entries)
        and _fits(entries)
    )


def bounded_pack(
    entries: Sequence[EvidenceEntry], *,
    required_employees: Collection[str] = (),
    required_fields: Collection[str] = (),
    required_statuses: Collection[str] = (),
    prefix: EvidencePack = EvidencePack(),
) -> EvidencePack:
    """Reserve required coverage, then add complete entries in rank order."""

    approved = tuple(project(entry) for entry in entries)
    packed = list(prefix.entries)
    existing = {source_key(entry): index for index, entry in enumerate(packed)}
    chosen: dict[int, EvidenceEntry] = {}
    chosen_origins: dict[tuple, int] = {}

    def consider(index: int) -> bool:
        entry = approved[index]
        if not (entry.source_file and entry.source_page_or_row):
            return False
        if any(getattr(entry, name) is None for name in required_fields):
            return False
        origin = source_key(entry)
        if origin in existing:
            position = existing[origin]
            selected = packed[position]
            packed[position] = replace(
                selected, retrieval_sources=tuple(dict.fromkeys(selected.retrieval_sources + entry.retrieval_sources)),
            )
            return True
        if origin in chosen_origins:
            position = chosen_origins[origin]
            selected = chosen[position]
            chosen[position] = replace(
                selected, retrieval_sources=tuple(dict.fromkeys(selected.retrieval_sources + entry.retrieval_sources)),
            )
            return True
        entry = replace(entry, citation_id=str(len(packed) + len(chosen) + 1))
        if not _fits([*packed, *chosen.values(), entry]):
            trim = {field: None for field in _OPTIONAL_TIMES if field not in required_fields}
            trimmed = {position: replace(item, **trim) for position, item in chosen.items()}
            entry = replace(entry, **trim)
            if not _fits([*packed, *trimmed.values(), entry]):
                return False
            chosen.update(trimmed)
        chosen[index] = entry
        chosen_origins[origin] = index
        return True

    requirements = {("employee_id", target) for target in required_employees}
    requirements.update(("status", status) for status in required_statuses)

    def coverage(entry: EvidenceEntry) -> set[tuple[str, str]]:
        return {(field, value) for field, value in requirements if getattr(entry, field) == value}

    def reserve(*, prefer_compact: bool) -> bool:
        pending = requirements.difference(*(coverage(entry) for entry in packed))
        while pending:
            ranked = []
            for index, entry in enumerate(approved):
                origin = source_key(entry)
                if origin in existing or origin in chosen_origins:
                    continue
                matches = len(pending & coverage(entry))
                if matches:
                    cost = len(serialize_evidence((entry,)).encode("utf-8")) + len(
                        (entry.source_file + entry.source_page_or_row).encode("utf-8")
                    ) if prefer_compact else 0
                    ranked.append((-matches, cost, index))
            for _, _, index in sorted(ranked):
                if consider(index):
                    pending.difference_update(coverage(chosen[index]))
                    break
            else:
                return False
        return True

    if not reserve(prefer_compact=False):
        chosen.clear()
        chosen_origins.clear()
        if not reserve(prefer_compact=True):
            return EvidencePack()

    for index in range(len(approved)):
        if index not in chosen:
            consider(index)
    packed.extend(
        replace(chosen[index], citation_id=str(position))
        for position, index in enumerate(sorted(chosen), start=len(packed) + 1)
    )
    return EvidencePack(tuple(packed), serialize_evidence(packed))
