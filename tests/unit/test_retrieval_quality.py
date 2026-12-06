"""Retrieval rules without a running API, Redis, or vector service."""

from dataclasses import replace

import pytest

from app.domain.models import RequestContext
from app.retrieval.confidence import CONFIDENCE
from app.retrieval.quality import Candidate, assess_document
from app.retrieval.rewrite import RewriteFailure, prepare_question
from app.stores.metadata.store import MetadataStore, StoredChunk

SCOPE = RequestContext(
    product_id="attendance_intelligence", tenant_id="tenant_a", entity_id="ENT-ENG",
    module="attendance", role="hr_admin", classification="internal",
)


def candidate_chunk() -> StoredChunk:
    return StoredChunk(
        id="chunk-1", document_id="doc-1", document_version=1, record_id=1,
        text="2026-03-12 E002 Arun Mehta Engineering present source.csv row 2",
        source_file="source.csv", source_page_or_row="row 2",
        employee_id="E002", employee_name="Arun Mehta", department="Engineering",
        attendance_date="2026-03-12", attendance_status="present", extraction_confidence=1.0,
        review_status="accepted", document_status="active",
        product_id=SCOPE.product_id, tenant_id=SCOPE.tenant_id, entity_id=SCOPE.entity_id,
        module=SCOPE.module, classification=SCOPE.classification,
    )


def test_rewrite_normalizes_whitespace_preserves_id_case_and_intersects_dates():
    rewritten = prepare_question(
        "  Please SHOW the source evidence for e002 and Arun Mehta  on  9-13 March 2026.  ",
        on_date="2026-03-12",
    )
    assert rewritten.text == "e002 and Arun Mehta on 9-13 March 2026."
    assert rewritten.ids == ("e002",)
    assert rewritten.names == ("Arun Mehta",)
    assert rewritten.window == ("2026-03-12", "2026-03-12")


@pytest.mark.parametrize(
    ("text", "date_filter", "reason"),
    [
        ("Show E002 evidence on Monday.", None, "invalid_question_date"),
        ("Show E002 evidence on 2026-02-30.", None, "invalid_question_date"),
        ("Show E002 evidence on 12 March 2026 or 13 March 2026.", None, "invalid_question_date"),
        ("Show E002 evidence on 2026-03-12.", "2026-03-11", "conflicting_dates"),
    ],
)
def test_dates_fail_closed(text, date_filter, reason):
    with pytest.raises(RewriteFailure) as failure:
        prepare_question(text, on_date=date_filter)
    assert failure.value.reason == reason


def test_ranking_deduplicates_same_id_and_canonical_record_but_keeps_distinct_sources():
    store = MetadataStore()
    request = prepare_question("Show Engineering evidence on 12 March 2026.")
    first = candidate_chunk()
    alias = replace(first, id="vector-alias")
    other = replace(first, id="chunk-2", document_id="doc-2", record_id=2, source_file="other.csv")
    candidates = [
        Candidate(first, ("keyword",)),
        Candidate(first, ("vector",), 2),
        Candidate(alias, ("vector",), 0),
        Candidate(other, ("vector",), 1),
    ]

    first_run = assess_document(store, SCOPE, {SCOPE.entity_id}, request, candidates, ())
    second_run = assess_document(store, SCOPE, {SCOPE.entity_id}, request, list(reversed(candidates)), ())

    assert first_run == second_run
    assert [item.chunk.id for item in first_run.candidates] == ["vector-alias", "chunk-2"]
    assert first_run.candidates[0].sources == ("keyword", "vector")
    assert first_run.confidence == CONFIDENCE["limited"]


@pytest.mark.parametrize(
    ("extraction_confidence", "source_line", "expected"),
    [
        (0.8, "row 2", "high"),
        (0.799, "row 2", "limited"),
        (float("nan"), "row 2", "unavailable"),
        (1.0, "", "unavailable"),
    ],
)
def test_confidence_and_citation_boundaries(extraction_confidence, source_line, expected):
    store = MetadataStore()
    chunk = replace(candidate_chunk(), extraction_confidence=extraction_confidence, source_page_or_row=source_line)
    result = assess_document(
        store, SCOPE, {SCOPE.entity_id}, prepare_question("Show evidence for E002."),
        [Candidate(chunk, ("keyword",))], ("E002",),
    )
    assert result.confidence == CONFIDENCE[expected]
    assert bool(result.candidates) == (expected != "unavailable")



def test_budget_reserves_overlapping_requirements_and_compact_sources(monkeypatch):
    from app.retrieval import limits
    from app.retrieval.contracts import EvidenceEntry
    from app.retrieval.packing import bounded_pack

    first = EvidenceEntry(
        citation_id="", document_id="first", document_version=1, record_id=1, chunk_id="first",
        source_file="long-" + "x" * 450, source_page_or_row="row 1",
        employee_id="E002", attendance_date="2026-03-12", status="present",
    )
    second = replace(first, document_id="second", record_id=2, chunk_id="second", source_file="s.csv", status="absent")
    third = replace(first, document_id="third", record_id=3, chunk_id="third", source_file="t.csv", employee_id="E003")

    with monkeypatch.context() as budget:
        budget.setattr(limits, "MAX_PACKED_ENTRIES", 1)
        overlap = bounded_pack([first, second], required_employees=("E002",), required_statuses=("absent",))
    assert [entry.document_id for entry in overlap.entries] == ["second"]

    monkeypatch.setattr(limits, "MAX_PACKED_BYTES", 760)
    compact = bounded_pack([first, second, third, second], required_employees=("E002", "E003"))
    assert [entry.document_id for entry in compact.entries] == ["second", "third"]
