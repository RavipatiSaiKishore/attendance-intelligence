"""Render validated evidence with trusted source metadata and deterministic totals."""

from dataclasses import replace

from app.generation.contracts import GenerationTask
from app.generation.validation import VerifiedPresentation
from app.retrieval.confidence import CONFIDENCE, LIMITED_EVIDENCE, LIMITED_SEARCH
from app.retrieval.contracts import RetrievalResult
from app.retrieval.evidence import citation_key, unique_citations
from app.retrieval.packing import packed_citation

_FIELD_LABELS = {
    "status": "status",
    "department": "department",
    "employee_name": "employee name",
    "check_in": "check-in",
    "check_out": "check-out",
    "total_hours": "total hours",
}


def render_presentation(
    result: RetrievalResult, task: GenerationTask, verified: VerifiedPresentation,
) -> RetrievalResult:
    citations = []
    lines = [result.structured_answer] if result.structured_answer is not None else []
    seen = set()
    for entry in verified.entries:
        citation = packed_citation(entry)
        key = citation_key(citation)
        if key in seen:
            continue
        seen.add(key)
        citations.append(citation)
        reference = f"{citation.source_file} {citation.source_page_or_row}"
        if task.presentation == "source_reference":
            lines.append(f"{citation.attendance_date} {citation.employee_id} {reference}")
            continue
        fields = []
        for field in task.fields:
            value = getattr(entry, field)
            if field == "status":
                value = value.replace("_", " ")
            fields.append(f"{_FIELD_LABELS[field]} {value}")
        subject = f"{entry.employee_name} ({citation.employee_id})" if "status" in task.fields and entry.employee_name else citation.employee_id
        lines.append(f"{subject} on {citation.attendance_date}: {', '.join(fields)}. Source {reference}.")
    if result.confidence == CONFIDENCE["limited"]:
        lines.append(LIMITED_SEARCH if "document_search_unavailable" in result.reasons else LIMITED_EVIDENCE)
    return replace(
        result,
        answer="\n".join(lines),
        citations=tuple(unique_citations([*result.structured_citations, *citations])),
    )
