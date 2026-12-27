"""Store-independent rules shared by routing and structured calculation."""

import re
from typing import Literal

from app.domain.models import RouteName as RouteName
from app.domain.concepts import normalize_status_phrases

StructuredIntent = Literal[
    "present_on", "count_present", "average", "highest_department", "highest_employee", "lowest",
    "employee_threshold", "date_coverage", "status_lookup", "count_status", "total_hours",
]

_TOKEN = re.compile(r"[^\W_]+")
_DOCUMENT_TOKENS = {"source", "evidence", "citation"}
_RECORD_ORIGIN = re.compile(r"\bwhere\s+the\s+record\s+came\s+from\b")
BELOW_PERCENT = re.compile(
    r"\b(?:less\s+than|below|under)\s+(\d{1,3}(?:\.\d{1,6})?)\s*(?:%|percent(?:age)?\b)",
    re.IGNORECASE,
)
EXACT_PERCENT = re.compile(
    r"\b(?:at|exactly|equal\s+to)\s+(\d{1,3}(?:\.\d{1,6})?)\s*(?:%|percent(?:age)?\b)", re.I,
)
ABOVE_PERCENT = re.compile(
    r"\b(?:above|over|(?:more|greater|higher)\s+than)\s+(\d{1,3}(?:\.\d{1,6})?)\s*(?:%|percent(?:age)?\b)",
    re.I,
)
MINIMUM_PERCENT = re.compile(
    r"\b(?:at\s+least|at\s+or\s+above|minimum(?:\s+of)?)\s+(\d{1,3}(?:\.\d{1,6})?)\s*(?:%|percent(?:age)?\b)"
    r"|(?<![\w.−-])(\d{1,3}(?:\.\d{1,6})?)\s*(?:%|percent(?:age)?\b)\s+or\s+(?:higher|more)\b", re.I,
)
ALL_DATES = re.compile(
    r"\b(?:all\s+(?:available\s+)?dates|every\s+date|"
    r"(?:the\s+)?(?:lowest|earliest|first)\s+date\s+to\s+(?:the\s+)?(?:highest|latest|last)\s+date)\b",
    re.IGNORECASE,
)
DATE_COVERAGE = re.compile(
    r"^(?:(?:in|for) (?P<label>[\w .-]+?) (?P<source>department|file)[ ,]+)?"
    r"(?:what (?:is|are) (?:the )?|show (?:me )?(?:the )?)"
    r"(?P<first>lowest|earliest|first|highest|latest|last) (?:attendance )?date"
    r"(?: and (?:what is (?:the )?|the )?(?P<second>lowest|earliest|first|highest|latest|last) (?:attendance )?date)?"
    r"[?.]?$",
    re.IGNORECASE,
)
CLOCK_QUESTION = re.compile(
    r"\b(?:what\s+time|when)\s+did\s+([^?;.!]+?)\s+"
    r"(?:check[ -]+(?:in|out)|clock[ -]+(?:in|out)|sign[ -]+(?:in|out)|arrive|depart)\b", re.IGNORECASE,
)


_NEGATED_ATTENDANCE = re.compile(
    r"\b(?:not|never|without|wasn['\u2019]t|weren['\u2019]t|isn['\u2019]t|aren['\u2019]t)\s+"
    r"(?:marked\s+|actually\s+)?(?:present|absent|attend(?:ed)?|on\s+leave|work(?:ing)?\s+from\s+home|"
    r"below|under|less\s+than|at\s+least|above|over|(?:more|greater|higher)\s+than|"
    r"exactly|equal\s+to|at\s+\d+|highest|lowest)\b",
    re.IGNORECASE,
)


def has_negated_attendance(question: str) -> bool:
    normalized = normalize_status_phrases(question)
    return _NEGATED_ATTENDANCE.search(normalized) is not None or bool(re.search(r"\b(?:not|never|without|wasn['’]t|weren['’]t|isn['’]t|aren['’]t)\s+WFH\b", normalized, re.I))


def question_tokens(question: str) -> set[str]:
    return set(_TOKEN.findall(normalize_status_phrases(question).casefold()))


STATUS_LABELS = {"work_from_home": "Working from home", "absent": "Absent",
                 "leave": "On leave", "holiday": "Holiday"}


def requested_statuses(tokens: set[str]) -> set[str]:
    statuses = tokens & {"absent", "leave", "holiday", "present"}
    if "wfh" in tokens or ({"from", "home"} <= tokens and tokens & {"work", "worked", "working"}):
        statuses.add("work_from_home")
    return statuses


def structured_intent(tokens: set[str]) -> StructuredIntent | None:
    if "hours" in tokens and tokens & {"work", "worked", "working", "attendance"} and (
        "sum" in tokens or "total" in tokens or {"how", "many"} <= tokens
    ):
        return "total_hours"
    if "attendance" in tokens and tokens & {"employee", "employees", "staff", "who"} and (
        tokens & {"bad", "poor", "low", "below", "less", "under", "good", "least", "minimum", "higher", "more", "above", "greater", "over", "at", "exactly", "equal"}
    ):
        return "employee_threshold"
    if "present" in tokens and ({"how", "many"} <= tokens or "count" in tokens):
        return "count_present"
    if tokens & {"who", "employee", "employees", "staff", "people", "workers"} and requested_statuses(tokens) & STATUS_LABELS.keys():
        return "count_status" if {"how", "many"} <= tokens or "count" in tokens else "status_lookup"
    if {"who", "present"} <= tokens and tokens & {"was", "were", "is"}:
        return "present_on"
    if {"average", "attendance"} <= tokens:
        return "average"
    if "attendance" in tokens and tokens & {"lowest", "worst"}:
        return "lowest"
    if "attendance" in tokens and tokens & {"highest", "best"} and (tokens & {"employee", "employees", "who", "staff"}):
        return "highest_employee"
    if "highest" in tokens and tokens & {"department", "departments"}:
        return "highest_department"
    return None


def requests_document(question: str, tokens: set[str]) -> bool:
    text = question.casefold()
    return bool(tokens & _DOCUMENT_TOKENS or _RECORD_ORIGIN.search(text) or CLOCK_QUESTION.search(text))


def classify_route(question: str) -> RouteName:
    """Return the route label. Blank text and unrecognized words return none."""

    text = question.strip()
    if not text:
        return "none"
    if DATE_COVERAGE.fullmatch(" ".join(text.split())):
        return "structured"
    tokens = question_tokens(ALL_DATES.sub("", text))
    intent = structured_intent(tokens)
    document = requests_document(text, tokens)
    if document and (intent == "status_lookup" or (
        intent == "total_hours" and not ({"what", "sum"} & tokens or {"how", "many"} <= tokens)
    )):
        return "document"
    if intent in {"employee_threshold", "status_lookup", "count_status"}:
        return "structured"
    structured = intent is not None
    if structured and document:
        return "hybrid"
    if structured:
        return "structured"
    if document:
        return "document"
    return "none"
