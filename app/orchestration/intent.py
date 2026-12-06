"""Store-independent rules shared by routing and structured calculation."""

import re
from typing import Literal

from app.domain.models import RouteName as RouteName

StructuredIntent = Literal["present_on", "count_present", "average", "highest_department", "highest_employee", "lowest"]

_TOKEN = re.compile(r"[^\W_]+")
_DOCUMENT_TOKENS = {"source", "evidence", "citation"}
_RECORD_ORIGIN = re.compile(r"\bwhere\s+the\s+record\s+came\s+from\b")
CLOCK_QUESTION = re.compile(
    r"\b(?:what\s+time|when)\s+did\s+([^?;.!]+?)\s+"
    r"(?:check[ -]+(?:in|out)|arrive|depart)\b", re.IGNORECASE,
)


_NEGATED_ATTENDANCE = re.compile(
    r"\b(?:not|never|without|wasn['\u2019]t|weren['\u2019]t|isn['\u2019]t|aren['\u2019]t)\s+"
    r"(?:marked\s+|actually\s+)?(?:present|absent|attend(?:ed)?|on\s+leave|work(?:ing)?\s+from\s+home)\b",
    re.IGNORECASE,
)


def has_negated_attendance(question: str) -> bool:
    return _NEGATED_ATTENDANCE.search(question) is not None


def question_tokens(question: str) -> set[str]:
    return set(_TOKEN.findall(question.casefold()))


def structured_intent(tokens: set[str]) -> StructuredIntent | None:
    if "present" in tokens and ({"how", "many"} <= tokens or "count" in tokens):
        return "count_present"
    if {"who", "present"} <= tokens and tokens & {"was", "were", "is"}:
        return "present_on"
    if {"average", "attendance"} <= tokens:
        return "average"
    if {"lowest", "attendance"} <= tokens:
        return "lowest"
    if {"highest", "attendance"} <= tokens and tokens & {"employee", "employees"}:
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
    tokens = question_tokens(text)
    structured = structured_intent(tokens) is not None
    document = requests_document(text, tokens)
    if structured and document:
        return "hybrid"
    if structured:
        return "structured"
    if document:
        return "document"
    return "none"
