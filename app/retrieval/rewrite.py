"""Deterministic search preparation. Caller scope is never derived from text."""

import re
from dataclasses import dataclass

from app.retrieval.contracts import Reason
from app.retrieval.limits import EXACT_SEARCH_LIMIT as EXACT_LIMIT
from app.domain.concepts import REMOTE_WORK, unsupported_status_clause
from app.orchestration.intent import ABOVE_PERCENT, BELOW_PERCENT, EXACT_PERCENT, MINIMUM_PERCENT, CLOCK_QUESTION, has_negated_attendance
from app.orchestration.query import (
    FULL_DATE_RANGE, ISO_DATE, ISO_RANGE, MONTH_RANGE, SINGLE_DATE, extract_question_window,
)

MAX_QUESTION_BYTES = 4096
MAX_EMPLOYEE_LOOKUPS = 8

_EMPLOYEE_ID = re.compile(r"(?<![^\W_])E[0-9]+(?![^\W_])", re.IGNORECASE)
_DATE_LIKE = re.compile(
    r"\b(?:\d{1,4}[-/.]\d{1,2}(?:[-/.]\d{1,4})?|"
    r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|"
    r"aug(?:ust)?|sep(?:tember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\s+\d{1,4}|"
    r"today|yesterday|tomorrow|(?:last|next|this|on|for)\s+(?:week|month|year|monday|tuesday|"
    r"wednesday|thursday|friday|saturday|sunday))\b",
    re.IGNORECASE,
)
_UNSUPPORTED_DATE = re.compile(
    r"\b(?:(?:in|during|on|since|until|before|after|from)\s+"
    r"(?:jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|"
    r"aug(?:ust)?|sep(?:tember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)|"
    r"(?:last|past|next)\s+\d+\s+(?:days?|weeks?|months?|years?)|"
    r"this\s+(?:morning|afternoon|evening)|(?:during|in)\s+\d{4})\b",
    re.IGNORECASE,
)
_SOURCE_PREFIX = re.compile(
    r"^(?:(?:please\s+)?(?:show|find|give(?:\s+me)?|provide|cite)\s+(?:me\s+)?)?"
    r"(?:the\s+)?(?:source(?:\s+evidence)?|evidence|citation)(?:s)?\b[ :,-]*",
    re.IGNORECASE,
)
_SUBJECT = re.compile(
    r"\b(?:source(?:\s+evidence)?|evidence|citation)s?\s+(?:for|about|of)\s+([^?;.!]+)",
    re.IGNORECASE,
)
_POSSESSIVE_SUBJECT = re.compile(
    r"(?:\b(?:show|find|cite|give me|provide)\s+|^)([^!?;,.]+?)"
    r"(?:'s|\u2019s)\s+(?:source|evidence|citation)\b",
    re.IGNORECASE,
)
_NAME = re.compile(r"[^\W\d_]+(?:[-'][^\W\d_]+)*(?:\s+[^\W\d_]+(?:[-'][^\W\d_]+)*)+", re.UNICODE)
_NON_NAME = {
    "attendance", "department", "departments", "record", "records", "all", "everyone",
    "this", "that", "work", "source", "evidence", "policy", "employees", "engineering",
    "finance", "facilities", "people ops", "sales", "who", "was", "present",
    "employee", "staff", "worker", "workers", "wfh", "remote", "remotely", "telecommuting", "telecommuted",
}


@dataclass(frozen=True)
class SearchQuestion:
    text: str
    window: tuple[str, str] | None
    ids: tuple[str, ...]
    names: tuple[str, ...]
    question_dates: tuple[tuple[str, str] | None, bool]


class RewriteFailure(ValueError):
    def __init__(self, reason: Reason):
        self.reason = reason
        super().__init__(reason)


def prepare_question(
    question: str, on_date: str | None = None, window: tuple[str, str] | None = None,
) -> SearchQuestion:
    if len(question.encode("utf-8", errors="surrogatepass")) > MAX_QUESTION_BYTES:
        raise RewriteFailure("question_too_long")
    if has_negated_attendance(question) or unsupported_status_clause(question, evidence=True):
        raise RewriteFailure("unsupported_constraint")
    normalized = " ".join(question.split())
    original = question.strip()
    window, question_dates, remainder = parse_dates(normalized, on_date, window)
    if re.search(r"\b(?:except|excluding|without|not|never|unless)\b", remainder, re.I):
        raise RewriteFailure("unsupported_constraint")
    ids = tuple(dict.fromkeys(_EMPLOYEE_ID.findall(normalized)))
    names = _explicit_names(remainder)
    clock_subject = CLOCK_QUESTION.search(normalized)
    if clock_subject and not ids and not names:
        subject = clock_subject[1].strip()
        if subject.casefold() in {"he", "she", "they", "him", "her", "them", "someone", "employee",
                                  "the employee", "that employee", "this employee", "the person", "that person"}:
            raise RewriteFailure("missing_employee")
        if re.fullmatch(r"[^\W\d_]+", subject) and subject.casefold() not in _NON_NAME:
            names = (subject,)
    if clock_subject and window is None:
        raise RewriteFailure("missing_question_date")
    if len(ids) + len(names) > MAX_EMPLOYEE_LOOKUPS:
        raise RewriteFailure("too_many_subjects")
    rewritten = _SOURCE_PREFIX.sub("", normalized)
    if CLOCK_QUESTION.match(rewritten):
        rewritten = re.sub(r"^(?:what time|when) did\s+", "", rewritten, flags=re.I)
    rewritten = re.sub(r"^(?:for|about|of)\s+", "", rewritten, flags=re.I).strip()
    if not any(character.isalnum() for character in rewritten):
        rewritten = original
    return SearchQuestion(rewritten, window, ids, names, question_dates)


def parse_dates(
    normalized: str, on_date: str | None = None, window: tuple[str, str] | None = None,
) -> tuple[tuple[str, str] | None, tuple[tuple[str, str] | None, bool], str]:
    pieces = [
        *FULL_DATE_RANGE.finditer(normalized), *MONTH_RANGE.finditer(normalized), *ISO_RANGE.finditer(normalized),
    ]
    uses_range = bool(pieces)
    if len(pieces) > 1:
        raise RewriteFailure("invalid_question_date")
    if not pieces:
        pieces = [*ISO_DATE.finditer(normalized), *SINGLE_DATE.finditer(normalized)]
    if len(pieces) > 1:
        raise RewriteFailure("invalid_question_date")
    remainder = normalized
    parsed_window = None
    if pieces:
        piece = pieces[0]
        prefix = normalized[:piece.start()]
        if re.search(r"\b(?:since|before|after|until|around|except|excluding|not)(?:\s+on)?\s*$", prefix, re.I):
            raise RewriteFailure("invalid_question_date")
        if not uses_range and re.search(r"\b(?:between|from)\s*$", prefix, re.I):
            raise RewriteFailure("invalid_question_date")
        parsed_window = extract_question_window(piece.group())
        if parsed_window is None:
            raise RewriteFailure("invalid_question_date")
        remainder = normalized[:piece.start()] + " " + normalized[piece.end():]
    date_remainder = remainder
    for comparator in (MINIMUM_PERCENT, ABOVE_PERCENT, BELOW_PERCENT, EXACT_PERCENT):
        date_remainder = comparator.sub(" ", date_remainder)
    if _DATE_LIKE.search(date_remainder) or _UNSUPPORTED_DATE.search(date_remainder) or re.search(r"\b(?:on|since|before|after|between|from|until|for)\s+\d", date_remainder, re.I):
        raise RewriteFailure("invalid_question_date")
    windows = [value for value in (parsed_window, window, (on_date, on_date) if on_date else None) if value]
    if windows:
        window = max(start for start, _ in windows), min(end for _, end in windows)
        if window[0] > window[1]:
            raise RewriteFailure("conflicting_dates")
    return window, (parsed_window, uses_range), remainder


def _explicit_names(question: str) -> tuple[str, ...]:
    names = {}
    clauses = [match[1] for match in _SUBJECT.finditer(question)]
    clauses.extend(match[1] for match in _POSSESSIVE_SUBJECT.finditer(question))
    clauses.extend(match[1] for match in CLOCK_QUESTION.finditer(question))
    for clause in clauses:
        remote = REMOTE_WORK.search(clause)
        if remote and remote.start() > 0:
            clause = clause[:remote.start()]
        clause = re.split(r"\s+(?:on|from|for|in|during|as|show|ignore)\b|\(", clause, maxsplit=1, flags=re.I)[0]
        clause = re.sub(r"\b(?:and|or)\s*$", "", clause, flags=re.I)
        parts = re.split(r"\s+(?:and|or|&)\s+|,", clause, flags=re.I)
        coordinated = len(parts) > 1 and any(_NAME.fullmatch(part.strip()) for part in parts)
        for item in parts:
            name = item.strip()
            if (
                (_NAME.fullmatch(name) or (coordinated and name.isalpha()))
                and name.lower() not in _NON_NAME
                and not (set(name.lower().split()) & _NON_NAME)
            ):
                names.setdefault(name.lower(), name)
    return tuple(names.values())
