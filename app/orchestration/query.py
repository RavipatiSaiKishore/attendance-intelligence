"""Structured attendance questions.

Counts, averages, and attendance rankings are calculated from stored rows.
The metadata store applies scope before the calculator receives rows.
"""

from __future__ import annotations

import re
from collections.abc import Collection
from datetime import date
from fractions import Fraction
from decimal import Decimal
from math import isfinite
from typing import Literal

from pydantic import BaseModel, Field, PrivateAttr

from app.domain.models import AttendanceRecord, RequestContext
from app.orchestration.intent import (
    ABOVE_PERCENT, ALL_DATES, BELOW_PERCENT, DATE_COVERAGE, EXACT_PERCENT, MINIMUM_PERCENT,
    STATUS_LABELS, has_negated_attendance, question_tokens, requested_statuses, structured_intent,
)
from app.retrieval.confidence import CONFIDENCE, CONFLICTING_EVIDENCE
from app.domain.concepts import normalize_status_phrases, unsupported_status_clause
from app.retrieval.contracts import Citation as Citation
from app.retrieval.contracts import Reason
from app.retrieval.evidence import record_citation, unique_citations
from app.retrieval.packing import approved_label, safe_citation
from app.retrieval.quality import attendance_key, group_attendance
from app.stores.metadata.store import MetadataStore, ScopedAttendance

ATTENDED = {"present", "work_from_home"}
EXPECTED = {"present", "work_from_home", "absent", "leave"}
NON_ATTENDANCE_STATUSES = {"absent", "leave", "holiday"}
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
MONTH_RANGE = re.compile(r"(?<!-)\b(\d{1,2})\s*[–—-]\s*(\d{1,2})\s+([A-Za-z]+)\s+(\d{4})\b")
ISO_RANGE = re.compile(r"\b(\d{4}-\d{2}-\d{2})\s+(?:to|through|and)\s+(\d{4}-\d{2}-\d{2})\b", re.I)
FULL_DATE_RANGE = re.compile(
    r"\b(\d{1,2}\s+[A-Za-z]+\s+\d{4})\s*(?:[–—-]|\b(?:to|through)\b)\s*"
    r"(\d{1,2}\s+[A-Za-z]+\s+\d{4})\b", re.I,
)
_TEXT_SCOPE = re.compile(r"\b(?:only|except|excluding|within|among|outside)\b|\b(?:in|from|for|of)\s+[\w]", re.I)
_SCOPE_CLAUSE = re.compile(r"^\s*(?:only|except|excluding|within|among|outside|in|from|for)\b", re.I)
_DOCUMENT_CLAUSE = re.compile(r"\b(?:show|give|find|cite|provide)\s+(?:the\s+)?(?:source|evidence|citation)\b", re.I)
_DATE_QUALIFIER = re.compile(r"^\s*[,–—-]\s*([\w][^?;.!]*)")
_PERIOD_SUFFIX = re.compile(r"\b(?:the\s+)?(?:period|date range)\s*$", re.I)
_THRESHOLD_DEPARTMENT = re.compile(
    r"\b(?:in|for)\s+(?:the\s+)?(?P<label>[^\W\d_][\w -]{0,79}?)\s+department\b",
    re.I,
)
THRESHOLD_DATE_TYPO = re.compile(r"\bform(?=\s+\d)", re.I)
_PERCENT_UNIT = re.compile(r"%|\bpercent(?:age)?\b", re.I)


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


def split_threshold_department(question: str) -> tuple[str, str | None]:
    matches = list(_THRESHOLD_DEPARTMENT.finditer(question))
    if len(matches) != 1:
        return question, None
    match = matches[0]
    return question[:match.start()] + " " + question[match.end():], " ".join(match["label"].split())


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
    tokens = question_tokens(ALL_DATES.sub("", question))
    coverage = DATE_COVERAGE.fullmatch(" ".join(question.split()))
    kind = "date_coverage" if coverage else structured_intent(tokens)
    employee_ranking = kind == "highest_employee" or (
        kind == "lowest" and bool(tokens & {"employee", "employees", "staff", "who"})
    )
    all_dates = (kind in {"employee_threshold", "average", "total_hours", "highest_department", "lowest"} or employee_ranking) and bool(ALL_DATES.search(question))
    status_lookup = kind in {"status_lookup", "count_status"}
    statuses = requested_statuses(tokens) if status_lookup else set()
    if statuses and statuses <= NON_ATTENDANCE_STATUSES:
        statuses = {"absent"}
    status = next(iter(statuses)) if len(statuses) == 1 else None
    matching_statuses = NON_ATTENDANCE_STATUSES if status == "absent" else {status}
    department = None
    scope_question = question
    cutoff = None
    if kind in {"employee_threshold", "average", "present_on", "count_present", "total_hours"} or employee_ranking or status_lookup:
        scope_question, department = split_threshold_department(question)
        scope_question = THRESHOLD_DATE_TYPO.sub("from", scope_question)
    comparison = "below"
    if kind == "employee_threshold":
        minimums = [left or right for left, right in MINIMUM_PERCENT.findall(question)]
        remaining = MINIMUM_PERCENT.sub(" ", question)
        above = ABOVE_PERCENT.findall(remaining)
        exact = EXACT_PERCENT.findall(remaining)
        comparison = "at or above" if minimums else "above" if above else "at exactly" if exact else "below"
        matches = BELOW_PERCENT.findall(question) + minimums + above + exact
        if len(matches) == 1 and len(_PERCENT_UNIT.findall(question)) == 1 and Fraction(matches[0]) <= 100:
            cutoff = matches[0]
    ranking = kind in {"highest_employee", "highest_department", "lowest", "employee_threshold"}
    daily = kind in {"present_on", "count_present"}
    if question_dates is not None:
        parsed, uses_range = question_dates
        window = parsed if ranking or status_lookup or kind in {"average", "total_hours"} or uses_range != daily else None
    elif ranking or status_lookup or kind in {"average", "total_hours"}:
        window = extract_question_window(question)
    elif daily:
        day = _single_day(question)
        window = (day, day) if day else None
    else:
        window = _range(question)
    # An explicit API date filter can supply a missing date or narrow a daily query.
    if on_date is not None and window is None and (
        question_dates is None or question_dates[0] is None or daily
    ):
        window = (on_date, on_date)
    if entity_filter:
        answer_context = context.model_copy(update={"entity_id": entity_filter})
    else:
        answer_context = context
    if has_negated_attendance(question):
        answer = _unavailable(answer_context, "Negated attendance questions are unsupported.")
        answer._reason = "unsupported_constraint"
        return answer
    if unsupported_status_clause(question) and kind in {"status_lookup", "present_on", "count_present"}:
        return _unavailable(answer_context, "Ask for one supported attendance status and date range.")
    if employee_ranking and tokens & {"highest", "best"} and tokens & {"lowest", "worst"}:
        return _unavailable(answer_context, "Choose either highest or lowest attendance for this query.")
    restricted_question = ALL_DATES.sub("", scope_question) if all_dates or status_lookup else scope_question
    if status_lookup:
        restricted_question = normalize_status_phrases(restricted_question)
        if unsupported_status_clause(question):
            return _unavailable(answer_context, "Ask for one supported attendance status and date range.")
        if status not in STATUS_LABELS:
            return _unavailable(answer_context, "Which single attendance status should I look up?")
        if tokens & {"except", "excluding", "without", "not", "never", "since", "during"}:
            return _unavailable(answer_context, "Ask for employees with one status and optionally a date or date range.")
    if not coverage and has_unsupported_calculation_scope(restricted_question, department):
        answer = _unavailable(answer_context, "The attendance restriction is unsupported. Use an authorized entity, a supported department phrase, or a date filter.")
        answer._reason = "unsupported_constraint"
        return answer
    if kind is None:
        return _unavailable(answer_context, "No attendance evidence answers this question.")
    if kind == "employee_threshold" and cutoff is None:
        return _unavailable(answer_context, "Specify an attendance cutoff, such as below 90%, and a date range.")
    if employee_ranking and _PERCENT_UNIT.search(question):
        return _unavailable(answer_context, "For highest or lowest attendance, enter a date range without a cutoff.")
    if all_dates and window is not None:
        return _unavailable(answer_context, "Choose all dates or a specific date range.")
    if coverage or all_dates or (status_lookup and window is None):
        window = (date.min.isoformat(), date.max.isoformat())
    if employee_ranking and department is None and tokens & {"department", "departments"}:
        return _unavailable(answer_context, "Should I rank employees or departments? Ask again with one group and a date range.")
    if window is None:
        dates = "a date, such as 12 March 2026" if daily else "a date range, such as 9-13 March 2026, or a single date"
        answer = _unavailable(answer_context, f"Please ask again with {dates}.")
        answer._reason = "invalid_question_date" if daily and question_dates and question_dates[1] else "missing_question_date"
        return answer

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

    if coverage:
        return _date_coverage(answer_context, scoped, coverage)

    if department is not None:
        scoped = [
            entry for entry in scoped
            if " ".join(entry.record.department.split()).casefold() == department.casefold()
        ]
        if not scoped:
            return _unavailable(answer_context, "No confirmed attendance records were found for that department in the selected scope and dates.")

    groups = group_attendance(scoped)
    records = []
    citeable = {}
    for key, group in groups.items():
        if len({_calculation_facts(entry.record, kind, status=status) for entry in group}) > 1:
            unavailable = _unavailable(answer_context, CONFLICTING_EVIDENCE)
            unavailable._reason = "conflicting_evidence"
            return unavailable
        representative = group[0].record
        if status_lookup:
            if kind != "count_status" and representative.status not in matching_statuses:
                continue
        elif (kind == "present_on" and representative.status not in ATTENDED) or (
            not daily and kind != "total_hours" and representative.status not in EXPECTED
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
    if (all_dates or (status_lookup and window == (date.min.isoformat(), date.max.isoformat()))) and scoped:
        dates = [entry.record.attendance_date for entry in scoped]
        window = min(dates), max(dates)
    if kind == "count_status":
        if not records:
            return _unavailable(answer_context, "No confirmed attendance records were found for the selected dates.")
        label = "absent, on leave, or on holiday" if status == "absent" else STATUS_LABELS[status].lower()
        matched = [row for row in records if row.status in matching_statuses]
        count = len({(row.entity_id, row.employee_id) for row in matched})
        answer = _answered(
            answer_context, answer=f"Employees {label} from {window[0]} to {window[1]}: {count} distinct employee{'s' if count != 1 else ''}.",
            records=matched or records,
        )
    elif status_lookup:
        answer = _status_answer(answer_context, records, status)
    elif kind == "total_hours":
        answer = _total_hours(answer_context, records, window)
    elif daily:
        answer = _present_on(answer_context, records, window[0], count_only=kind == "count_present")
    elif kind == "average":
        answer = _average(answer_context, records, window)
    elif cutoff is not None:
        if all_dates and scoped:
            dates = [entry.record.attendance_date for entry in scoped]
            window = min(dates), max(dates)
        answer = _employees_by_cutoff(answer_context, records, window, cutoff, department=department, comparison=comparison)
    else:
        if all_dates and scoped:
            dates = [entry.record.attendance_date for entry in scoped]
            window = min(dates), max(dates)
        answer = _compare_attendance(
            answer_context, records, window, lowest=kind == "lowest", by_employee=employee_ranking,
        )
    answer._scoped_evidence = tuple(
        entry for record in answer._cited_records for entry in citeable[attendance_key(record)]
    )
    ordered = sorted(answer.scoped_evidence, key=lambda entry: (
        entry.record.attendance_date, entry.record.employee_id, entry.record.source_page_or_row,
    ))
    answer.citations = unique_citations([safe_citation(record_citation(entry)) for entry in ordered])
    return answer


def _date_coverage(
    context: RequestContext, entries: list[ScopedAttendance], question: re.Match[str],
) -> QueryAnswer:
    label = (question["label"] or "").casefold()
    source = question["source"]
    if source and source.lower() == "department":
        entries = [entry for entry in entries if entry.record.department.casefold() == label]
    elif source:
        label_tokens = question_tokens(label)
        entries = [
            entry for entry in entries
            if label_tokens <= question_tokens(entry.record.source_file)
        ]
        if len({entry.record.source_file for entry in entries}) > 1:
            return _unavailable(context, "More than one permitted file matches. Include the full filename.")
    entries = [
        entry for entry in entries if entry.record.source_file.strip() and entry.record.source_page_or_row.strip()
    ]
    if not entries:
        return _unavailable(context, "No confirmed attendance records were found for that scope.")
    start = min(entry.record.attendance_date for entry in entries)
    end = max(entry.record.attendance_date for entry in entries)
    limits = {word.lower() for word in (question["first"], question["second"]) if word}
    lines = []
    dates = set()
    if limits & {"lowest", "earliest", "first"}:
        lines.append(f"Earliest attendance date: {start}.")
        dates.add(start)
    if limits & {"highest", "latest", "last"}:
        lines.append(f"Latest attendance date: {end}.")
        dates.add(end)
    evidence = [entry for entry in entries if entry.record.attendance_date in dates]
    result = _answered(context, answer=" ".join(lines), records=[entry.record for entry in evidence])
    result._scoped_evidence = tuple(evidence)
    result.citations = unique_citations([safe_citation(record_citation(entry)) for entry in evidence])
    return result


_CALCULATION_WORDS = frozenset("""
    a an the please show give find share with me tell list name provide get calculate compute
    what which who how many count number total employee employees staff people person persons worker workers department departments
    attendance percentage percent rate average highest lowest best worst good bad poor high low below above under over
    less more greater higher lower than minimum least equal exactly at or and to of was were is are had have has
    been did do on for from in during between all available dates date range period this that those each
    present absent leave holiday wfh work worked working home hours hour sum record records data report
    thanks thank you can could would want know need form our overall recorded confirmed combined s
""".split())


def has_unsupported_calculation_scope(question: str, department: str | None) -> bool:
    if department is not None and question_tokens(MINIMUM_PERCENT.sub("", question)) & {
        "department", "departments", "not", "without", "or",
    }:
        return True
    return _has_unsupported_text_scope(question)


def _has_unsupported_text_scope(question: str) -> bool:
    # Dates are handled by the date parser and evidence-only clauses do not narrow the calculator.
    remainder = question
    for pattern in (FULL_DATE_RANGE, ISO_RANGE, MONTH_RANGE, ISO_DATE, SINGLE_DATE):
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
        tokens = question_tokens(calculation)
        if (structured_intent(tokens) or _SCOPE_CLAUSE.match(calculation)) and _TEXT_SCOPE.search(calculation):
            return True
        # A supported operation must not silently ignore an employee, condition, or other
        # qualifier embedded in the calculation clause. Separate source requests are
        # evaluated by the document leg.
        if structured_intent(tokens) and {word for word in tokens if not word.isdecimal()} - _CALCULATION_WORDS:
            return True
    return False


def _calculation_facts(record: AttendanceRecord, kind: str, *, status: str | None = None) -> tuple:
    if status is not None:
        if record.status == status or (status == "absent" and record.status in NON_ATTENDANCE_STATUSES):
            return record.status, record.employee_name, record.department
        return (False,)
    if kind == "total_hours":
        return (record.status in ATTENDED, record.total_hours if record.status in ATTENDED else None)
    if kind == "count_present":
        return (record.status in ATTENDED,)
    if kind == "present_on":
        if record.status in ATTENDED:
            return record.status, record.employee_name, record.department
        return (False,)
    expected = record.status in EXPECTED
    department = record.department if expected and kind in {"highest_department", "lowest"} else None
    return expected, record.status in ATTENDED, department


def _status_answer(context: RequestContext, records: list[AttendanceRecord], status: str) -> QueryAnswer:
    label = "Absent, on leave, or on holiday" if status == "absent" else STATUS_LABELS[status]
    if not records:
        return _unavailable(context, f"No confirmed records for {label.lower()} in the selected scope and dates.")
    employees: dict[tuple[str, str], list[AttendanceRecord]] = {}
    for row in records:
        employees.setdefault((row.entity_id, row.employee_id), []).append(row)
    lines = [label]
    for (entity_id, employee_id), rows in sorted(employees.items()):
        names = {approved_label(row.employee_name) for row in rows}
        name = next(iter(names)) if len(names) == 1 else None
        identifier = approved_label(employee_id) or "[redacted]"
        employee = f"{name} ({identifier})" if name else identifier
        if sum(key[1] == employee_id for key in employees) > 1:
            employee += f" [{approved_label(entity_id) or '[redacted]'}]"
        dates = ", ".join(sorted({
            f"{row.attendance_date} ({STATUS_LABELS[row.status]})" if status == "absent" else row.attendance_date
            for row in rows
        }))
        lines.append(f"{employee}: {dates}")
    return _answered(context, answer="\n".join(lines), records=records)


def _present_on(
    context: RequestContext, records: list[AttendanceRecord], day: str, *, count_only: bool,
) -> QueryAnswer:
    matched = [row for row in records if row.attendance_date == day and row.status in ATTENDED]
    if count_only and records:
        count = len(matched)
        label = "employee" if count == 1 else "employees"
        return _answered(
            context, answer=f"Present on {day}: {count} {label}.", records=records,
            present_employee_ids=sorted(row.employee_id for row in matched),
        )
    if not matched:
        return _unavailable(context, f"No confirmed attendance evidence for {day}.")
    matched.sort(key=lambda row: (row.employee_id, row.entity_id))
    names = ", ".join(
        f"{approved_label(row.employee_id) or '[redacted]'} "
        f"{approved_label(row.employee_name) or '[redacted]'} "
        f"({approved_label(row.department) or '[redacted]'})"
        + (" (WFH)" if row.status == "work_from_home" else "")
        + (f" [{approved_label(row.entity_id) or '[redacted]'}]"
           if sum(other.employee_id == row.employee_id for other in matched) > 1 else "")
        for row in matched
    )
    return _answered(
        context,
        answer=f"Present on {day}: {names}.",
        records=matched,
        present_employee_ids=[row.employee_id for row in matched],
    )


def _total_hours(context: RequestContext, records: list[AttendanceRecord], window: tuple[str, str]) -> QueryAnswer:
    if not records:
        return _unavailable(context, "No confirmed attendance records were found for the selected dates.")
    attended = [row for row in records if row.status in ATTENDED]
    if any(row.total_hours is None or not isfinite(row.total_hours) or not 0 <= row.total_hours <= 24 for row in attended):
        return _unavailable(context, "Some confirmed attended days have missing or invalid hours. The total requires source review.")
    total = sum((Decimal(str(row.total_hours)) for row in attended), Decimal(0))
    return _answered(context, answer=f"Total hours worked from {window[0]} to {window[1]}: {total:.2f} hours across {len(attended)} attended employee-days.",
                     records=records)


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


def _employees_by_cutoff(
    context: RequestContext, records: list[AttendanceRecord], window: tuple[str, str], cutoff: str,
    *, department: str | None = None, comparison: str = "below",
) -> QueryAnswer:
    if not records:
        return _unavailable(context, "No confirmed attendance records with expected days were found.")
    groups: dict[tuple[str, str], list[AttendanceRecord]] = {}
    for row in records:
        groups.setdefault((row.entity_id, row.employee_id), []).append(row)
    threshold = Fraction(cutoff)
    matches = []
    cited = []
    for (entity, employee), days in sorted(groups.items()):
        attended = sum(row.status in ATTENDED for row in days)
        rate = Fraction(100 * attended, len(days))
        displayed_rate = f"{float(rate):.2f}"
        qualifies = (
            rate >= threshold if comparison == "at or above" else
            rate > threshold if comparison == "above" else
            Fraction(displayed_rate) == threshold if comparison == "at exactly" else rate < threshold
        )
        if not qualifies:
            continue
        names = {approved_label(row.employee_name) for row in days}
        name = next(iter(names)) if len(names) == 1 else None
        identifier = approved_label(employee) or "[redacted]"
        label = f"{name} ({identifier})" if name else identifier
        matches.append(
            f"{label}, {approved_label(entity) or '[redacted]'}: "
            f"{displayed_rate}% ({attended} of {len(days)} expected days)."
        )
        cited.extend(days)
    period = f"from {window[0]} to {window[1]}"
    scope = f" in the {approved_label(department) or '[redacted]'} department" if department else ""
    heading = f"Employees {comparison} {cutoff}% attendance{scope} {period}."
    if not matches:
        heading = f"No employees had attendance {comparison} {cutoff}%{scope} {period}."
    return _answered(context, answer="\n".join([heading, *matches]), records=cited or records)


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
        for index, winner in enumerate(winners):
            names = {approved_label(row.employee_name) for row in cited if group(row) == winner}
            if len(names) == 1 and (name := next(iter(names))):
                labels[index] = f"{name} ({labels[index]})"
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

    if MONTH_RANGE.search(question) or ISO_RANGE.search(question) or FULL_DATE_RANGE.search(question):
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
    endpoint_match = ISO_RANGE.search(question) or FULL_DATE_RANGE.search(question)
    if endpoint_match:
        start = normalize_filter_date(endpoint_match.group(1))
        end = normalize_filter_date(endpoint_match.group(2))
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
