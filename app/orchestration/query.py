"""Structured attendance questions.

Counts, averages, and attendance rankings are calculated from stored rows.
The metadata store applies scope before the calculator receives rows.
"""

from __future__ import annotations

import re
from collections.abc import Collection
from datetime import date
from fractions import Fraction
from typing import Literal

from pydantic import BaseModel, Field, PrivateAttr

from app.domain.models import AttendanceRecord, RequestContext
from app.orchestration.intent import has_negated_attendance, question_tokens, structured_intent
from app.retrieval.confidence import CONFIDENCE, CONFLICTING_EVIDENCE
from app.retrieval.contracts import Citation as Citation
from app.retrieval.contracts import Reason
from app.retrieval.evidence import record_citation, unique_citations
from app.retrieval.packing import approved_label, safe_citation
from app.retrieval.quality import attendance_key, group_attendance
from app.stores.metadata.store import MetadataStore, ScopedAttendance

ATTENDED = {"present", "work_from_home"}
EXPECTED = {"present", "work_from_home", "absent", "leave"}
MONTHS = {
    "january": 1,
    "february": 2,
    "march": 3,
    "april": 4,
    "may": 5,
    "june": 6,
    "july": 7,
    "august": 8,
    "september": 9,
    "october": 10,
    "november": 11,
    "december": 12,
}
SINGLE_DATE = re.compile(r"\b(\d{1,2})\s+([A-Za-z]+)\s+(\d{4})\b")
ISO_DATE = re.compile(r"\b(\d{4}-\d{2}-\d{2})\b")
MONTH_RANGE = re.compile(r"\b(\d{1,2})\s*[–—-]\s*(\d{1,2})\s+([A-Za-z]+)\s+(\d{4})\b")
ISO_RANGE = re.compile(r"\b(\d{4}-\d{2}-\d{2})\s+(?:to|through|and)\s+(\d{4}-\d{2}-\d{2})\b", re.I)
_TEXT_SCOPE = re.compile(r"\b(?:only|except|excluding|within|among|outside)\b|\b(?:in|from|for|of)\s+[\w]", re.I)
_SCOPE_CLAUSE = re.compile(r"^\s*(?:only|except|excluding|within|among|outside|in|from|for)\b", re.I)
_DOCUMENT_CLAUSE = re.compile(r"\b(?:show|give|find|cite|provide)\s+(?:the\s+)?(?:source|evidence|citation)\b", re.I)
_DATE_QUALIFIER = re.compile(r"^\s*[,–—-]\s*([\w][^?;.!]*)")
_PERIOD_SUFFIX = re.compile(r"\b(?:the\s+)?(?:period|date range)\s*$", re.I)


class QueryAnswer(BaseModel):
    outcome: Literal["answered", "unavailable"]
    answer: str
    retrieval_mode: Literal["structured"] = "structured"
    citations: list[Citation] = Field(default_factory=list)
    confidence: float
    _reason: Reason | None = PrivateAttr(default=None)
    product_id: str
    tenant_id: str
    entity_id: str
    module: str
    role: str
    present_employee_ids: list[str] = Field(default_factory=list)
    departments: list[str] = Field(default_factory=list)
    attended: int | None = None
    expected_days: int | None = None
    _cited_records: tuple[AttendanceRecord, ...] = PrivateAttr(default=())
    _scoped_evidence: tuple[ScopedAttendance, ...] = PrivateAttr(default=())

    @property
    def reason(self) -> Reason | None:
        return self._reason

    @property
    def scoped_evidence(self) -> tuple[ScopedAttendance, ...]:
        return self._scoped_evidence


def answer_question(
    store: MetadataStore,
    context: RequestContext,
    question: str,
    *,
    on_date: str | None = None,
    entity_filter: str | None = None,
    allowed_entities: Collection[str] | None = None,
    question_dates: tuple[tuple[str, str] | None, bool] | None = None,
) -> QueryAnswer:
    tokens = question_tokens(question)
    kind = structured_intent(tokens)
    ranking = kind in {"highest_employee", "highest_department", "lowest"}
    daily = kind in {"present_on", "count_present"}
    if question_dates is not None:
        parsed, uses_range = question_dates
        window = parsed if ranking or uses_range != daily else None
    elif ranking:
        window = extract_question_window(question)
    elif daily:
        day = _single_day(question)
        window = (day, day) if day else None
    else:
        window = _range(question)
    if entity_filter:
        answer_context = context.model_copy(update={"entity_id": entity_filter})
    else:
        answer_context = context
    if has_negated_attendance(question):
        answer = _unavailable(answer_context, "Negated attendance questions are unsupported.")
        answer._reason = "unsupported_constraint"
        return answer
    if _has_unsupported_text_scope(question):
        answer = _unavailable(answer_context, "The attendance restriction is unsupported. Use an authorized entity or date filter.")
        answer._reason = "unsupported_constraint"
        return answer
    if kind is None:
        return _unavailable(answer_context, "No attendance evidence answers this question.")
    if kind == "highest_employee" and tokens & {"department", "departments"}:
        return _unavailable(answer_context, "Should I rank employees or departments? Ask again with one group and a date range.")
    if window is None:
        if ranking:
            return _unavailable(
                answer_context, "Please ask again with a date range, such as 9-13 March 2026, or a single date.",
            )
        dates = "a date, such as 12 March 2026" if daily else "a date range, such as 9-13 March 2026"
        return _unavailable(answer_context, f"Please ask again with {dates}.")

    entities = None if allowed_entities is None else frozenset(
        entity.strip() for entity in allowed_entities if entity.strip()
    )
    if entity_filter is not None:
        entities = (entity_filter,) if entities is None or entity_filter in entities else ()
    if entities is not None and not entities:
        scoped = []
    elif on_date is not None and not window[0] <= on_date <= window[1]:
        scoped = []
    else:
        if on_date is not None:
            window = (on_date, on_date)
        scoped = store.scoped_attendance(context, entities, window)

    groups = group_attendance(scoped)
    records = []
    citeable = {}
    for key, group in groups.items():
        if len({_calculation_facts(entry.record, kind) for entry in group}) > 1:
            unavailable = _unavailable(answer_context, CONFLICTING_EVIDENCE)
            unavailable._reason = "conflicting_evidence"
            return unavailable
        representative = group[0].record
        if (kind == "present_on" and representative.status != "present") or (
            not daily and representative.status not in EXPECTED
        ):
            continue
        sources = [
            entry for entry in group
            if entry.record.source_file.strip() and entry.record.source_page_or_row.strip()
        ]
        if not sources:
            return _unavailable(answer_context, "The attendance result has insufficient source references.")
        citeable[key] = sources
        records.append(sources[0].record)
    if daily:
        answer = _present_on(answer_context, records, window[0], count_only=kind == "count_present")
    elif kind == "average":
        answer = _average(answer_context, records, window)
    else:
        answer = _compare_attendance(
            answer_context, records, window, lowest=kind == "lowest", by_employee=kind == "highest_employee",
        )
    answer._scoped_evidence = tuple(
        entry for record in answer._cited_records for entry in citeable[attendance_key(record)]
    )
    ordered = sorted(answer.scoped_evidence, key=lambda entry: (
        entry.record.attendance_date, entry.record.employee_id, entry.record.source_page_or_row,
    ))
    answer.citations = unique_citations([safe_citation(record_citation(entry)) for entry in ordered])
    return answer


def _has_unsupported_text_scope(question: str) -> bool:
    # Dates are handled by the date parser and evidence-only clauses do not narrow the calculator.
    remainder = question
    for pattern in (ISO_RANGE, MONTH_RANGE, ISO_DATE, SINGLE_DATE):
        for match in pattern.finditer(remainder):
            qualifier = _DATE_QUALIFIER.match(remainder[match.end():])
            if qualifier:
                suffix = qualifier[1]
                tokens = question_tokens(suffix)
                if (
                    tokens - {"please", "thanks", "thank", "you"}
                    and not structured_intent(tokens) and not _DOCUMENT_CLAUSE.match(suffix)
                ):
                    return True
        remainder = pattern.sub(" ", remainder)
    for clause in re.split(r"[?;.!]", remainder):
        calculation = _PERIOD_SUFFIX.sub("", _DOCUMENT_CLAUSE.split(clause, maxsplit=1)[0])
        if (
            (structured_intent(question_tokens(calculation)) or _SCOPE_CLAUSE.match(calculation))
            and _TEXT_SCOPE.search(calculation)
        ):
            return True
    return False


def _calculation_facts(record: AttendanceRecord, kind: str) -> tuple:
    if kind == "count_present":
        return (record.status == "present",)
    if kind == "present_on":
        if record.status == "present":
            return True, record.employee_name, record.department
        return (False,)
    expected = record.status in EXPECTED
    department = record.department if expected and kind in {"highest_department", "lowest"} else None
    return expected, record.status in ATTENDED, department


def _present_on(
    context: RequestContext, records: list[AttendanceRecord], day: str, *, count_only: bool,
) -> QueryAnswer:
    matched = [row for row in records if row.attendance_date == day and row.status == "present"]
    if count_only and records:
        count = len({row.employee_id for row in matched})
        label = "employee" if count == 1 else "employees"
        return _answered(
            context, answer=f"Present on {day}: {count} {label}.", records=records,
            present_employee_ids=sorted({row.employee_id for row in matched}),
        )
    if not matched:
        return _unavailable(context, f"No confirmed attendance evidence for {day}.")
    matched.sort(key=lambda row: row.employee_id)
    names = ", ".join(
        f"{approved_label(row.employee_id) or '[redacted]'} "
        f"{approved_label(row.employee_name) or '[redacted]'} "
        f"({approved_label(row.department) or '[redacted]'})"
        for row in matched
    )
    return _answered(
        context,
        answer=f"Present on {day}: {names}.",
        records=matched,
        present_employee_ids=[row.employee_id for row in matched],
    )


def _average(context: RequestContext, records: list[AttendanceRecord], window: tuple[str, str]) -> QueryAnswer:
    eligible = _eligible(records, window)
    if not eligible:
        return _unavailable(
            context,
            f"No confirmed attendance evidence from {window[0]} to {window[1]}.",
        )
    attended = [row for row in eligible if row.status in ATTENDED]
    percent = round(len(attended) / len(eligible) * 100, 2)
    return _answered(
        context,
        answer=(
            f"Average attendance from {window[0]} to {window[1]} is {percent}% "
            f"({len(attended)} of {len(eligible)} expected days). "
            "Present and work-from-home count as attended. "
            "Holiday and unconfirmed rows are excluded."
        ),
        records=eligible,
        attended=len(attended),
        expected_days=len(eligible),
    )


def _compare_attendance(
    context: RequestContext,
    records: list[AttendanceRecord],
    window: tuple[str, str],
    *,
    lowest: bool,
    by_employee: bool,
) -> QueryAnswer:
    eligible = _eligible(records, window)
    if not eligible:
        return _unavailable(
            context,
            f"No confirmed attendance evidence from {window[0]} to {window[1]}.",
        )
    def group(row: AttendanceRecord) -> tuple[str, ...]:
        return (row.employee_id, row.entity_id) if by_employee else (row.department,)

    rates: dict[tuple[str, ...], tuple[int, int]] = {}
    for row in eligible:
        label = group(row)
        attended, total = rates.get(label, (0, 0))
        rates[label] = (attended + (1 if row.status in ATTENDED else 0), total + 1)
    proportions = {name: Fraction(attended, total) for name, (attended, total) in rates.items()}
    select = min if lowest else max
    selected = select(proportions.values())
    winners = sorted(name for name, proportion in proportions.items() if proportion == selected)
    cited = [row for row in eligible if group(row) in winners]
    percent = round(float(selected) * 100, 2)
    comparison = "Lowest" if lowest else "Highest"
    labels = [approved_label(winner[0]) or "[redacted]" for winner in winners]
    joined = ", ".join(labels)
    if by_employee:
        joined = ", ".join(
            f"{label} in {approved_label(winner[1]) or '[redacted]'} "
            f"({rates[winner][0]} of {rates[winner][1]} expected days)"
            for winner, label in zip(winners, labels, strict=True)
        )
    return _answered(
        context,
        answer=(
            f"{comparison} attendance from {window[0]} to {window[1]}: {joined} at {percent}%."
        ),
        records=cited,
        departments=[] if by_employee else labels,
        attended=sum(rates[name][0] for name in winners),
        expected_days=sum(rates[name][1] for name in winners),
    )


def _eligible(records: list[AttendanceRecord], window: tuple[str, str]) -> list[AttendanceRecord]:
    start, end = window
    return [
        row
        for row in records
        if start <= row.attendance_date <= end and row.status in EXPECTED
    ]


def normalize_filter_date(value: str) -> str | None:
    """Accept an ISO date or one calendar day written the same way as a question."""

    stripped = value.strip()
    if ISO_DATE.fullmatch(stripped):
        try:
            date.fromisoformat(stripped)
        except ValueError:
            return None
        return stripped
    match = SINGLE_DATE.fullmatch(stripped)
    if match is None:
        return None
    return _compose_date(int(match.group(1)), match.group(2), int(match.group(3)))


def extract_question_window(question: str) -> tuple[str, str] | None:
    """Read a supported range or day for hybrid evidence."""

    if MONTH_RANGE.search(question) or ISO_RANGE.search(question):
        return _range(question)
    day = _single_day(question)
    return (day, day) if day else None


def mentions_question_date(question: str) -> bool:
    return bool(ISO_DATE.search(question) or SINGLE_DATE.search(question))


def _single_day(question: str) -> str | None:
    if MONTH_RANGE.search(question):
        return None
    dates = [*ISO_DATE.finditer(question), *SINGLE_DATE.finditer(question)]
    if len(dates) != 1:
        return None
    return normalize_filter_date(dates[0].group())


def _range(question: str) -> tuple[str, str] | None:
    iso_match = ISO_RANGE.search(question)
    if iso_match:
        start = normalize_filter_date(iso_match.group(1))
        end = normalize_filter_date(iso_match.group(2))
        return (start, end) if start and end and start <= end else None
    match = MONTH_RANGE.search(question)
    if match is None:
        return None
    month = match.group(3)
    year = int(match.group(4))
    start = _compose_date(int(match.group(1)), month, year)
    end = _compose_date(int(match.group(2)), month, year)
    if start is None or end is None or start > end:
        return None
    return start, end


def _compose_date(day: int, month_name: str, year: int) -> str | None:
    month = MONTHS.get(month_name.lower())
    if month is None:
        return None
    try:
        return date(year, month, day).isoformat()
    except ValueError:
        return None


def _answered(
    context: RequestContext,
    *,
    answer: str,
    records: list[AttendanceRecord],
    present_employee_ids: list[str] | None = None,
    departments: list[str] | None = None,
    attended: int | None = None,
    expected_days: int | None = None,
) -> QueryAnswer:
    result = QueryAnswer(
        outcome="answered",
        answer=answer,
        confidence=CONFIDENCE["high"],
        product_id=context.product_id,
        tenant_id=context.tenant_id,
        entity_id=context.entity_id,
        module=context.module,
        role=context.role,
        present_employee_ids=present_employee_ids or [],
        departments=departments or [],
        attended=attended,
        expected_days=expected_days,
    )
    result._cited_records = tuple(records)
    return result


def _unavailable(context: RequestContext, answer: str) -> QueryAnswer:
    return QueryAnswer(
        outcome="unavailable",
        answer=answer,
        citations=[],
        confidence=CONFIDENCE["unavailable"],
        product_id=context.product_id,
        tenant_id=context.tenant_id,
        entity_id=context.entity_id,
        module=context.module,
        role=context.role,
    )
