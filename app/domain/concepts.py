"""Canonical attendance vocabulary shared by routing, retrieval and query embeddings."""

import re

REMOTE_WORK = re.compile(
    r"\b(?:wfh|work(?:s|ed|ing)?\s+(?:from|at)\s+(?:their\s+)?home|work(?:s|ed|ing)?\s+remotely|remotely\s+work(?:s|ed|ing)?|"
    r"remote[-\s]+work(?:ing|ers?)?|telecommut(?:e|es|ed|ing|ers?)|home[-\s]+based\s+work(?:ing|ers?)?)\b", re.I,
)
STATUS_PATTERNS = {
    "work_from_home": REMOTE_WORK,
    **{status: re.compile(rf"\b{status}\b", re.I) for status in ("present", "absent", "leave", "holiday")},
}
FIELD_PATTERNS = {
    "check_in": re.compile(r"\bcheck[-\s]*in\b|\barriv(?:al|e|ed|ing)\b|\bclock(?:ed|ing)?[-\s]+in\b", re.I),
    "check_out": re.compile(r"\bcheck[-\s]*out\b|\bdepart(?:ure|ed|ing)?\b|\bclock(?:ed|ing)?[-\s]+out\b", re.I),
    "total_hours": re.compile(r"\b(?:total\s+hours|hours\s+worked|working\s+hours|work\s+duration|duration\s+of\s+work)\b", re.I),
    "department": re.compile(r"\b(?:which|what)\s+department\b", re.I),
    "employee_name": re.compile(r"\bemployee(?:'s)?\s+name\b", re.I),
}


def normalize_status_phrases(text: str) -> str:
    return REMOTE_WORK.sub("WFH", text)


def status_concepts(text: str) -> set[str]:
    return {status for status, pattern in STATUS_PATTERNS.items() if pattern.search(text)}


def unsupported_status_clause(text: str, *, evidence: bool = False) -> bool:
    statuses = status_concepts(text)
    normalized = normalize_status_phrases(text).casefold()
    if re.search(r"\b(?:(?:present|absent|leave|holiday)\s+(?:and|or)\s+remote|remote\s+(?:and|or)\s+(?:present|absent|leave|holiday))\b", normalized):
        return True
    if not statuses:
        return False
    if re.search(r"\b(?:except|excluding|without|not|never|no|policy|policies|rules|eligibility)\b", normalized):
        return True
    # Existing structured absence reporting intentionally groups nonattendance statuses.
    return len(statuses) > 1 and (evidence or not statuses <= {"absent", "leave", "holiday"})
