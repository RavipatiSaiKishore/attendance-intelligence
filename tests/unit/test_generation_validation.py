"""Strict claim validation against request-issued evidence."""

import json
from dataclasses import replace

import pytest

from app.generation.contracts import ProviderResponse
from app.generation.service import prepare_provider_request
from app.generation.validation import validate_response
from app.retrieval.contracts import DocumentCoverage, EvidenceEntry, RetrievalRequest, RetrievalResult, RetrievalScope
from app.retrieval.packing import bounded_pack, packed_citation


def result_for(employee="E002", tenant="tenant_a", *, source_only=False):
    scope = RetrievalScope(
        product_id="attendance_intelligence", tenant_id=tenant, entity_id="ENT-ENG",
        module="attendance", role="hr_admin", classification="internal",
    )
    request = RetrievalRequest(tenant + "-request", scope, frozenset({"ENT-ENG"}), "question", "document")
    entry = EvidenceEntry(
        citation_id="", document_id=tenant + "-document", document_version=1, record_id=7, chunk_id="chunk",
        source_file="records.csv", source_page_or_row="row 9", employee_id=employee, attendance_date="2026-03-12",
        entity_id="ENT-ENG", check_in="09:08", total_hours=8.5, retrieval_sources=("keyword",),
    )
    pack = replace(bounded_pack((entry,)), request_id=request.request_id)
    return RetrievalResult(
        request, "document", "answered", "fallback", 1.0, (packed_citation(pack.entries[0]),),
        evidence_pack=pack, generation_allowed=True, document_outcome="answered",
        document_coverage=DocumentCoverage(
            () if source_only else ("check_in", "total_hours"), (employee,), (),
            ("2026-03-12", "2026-03-12"), ("1",),
        ),
    )


def response_for(*claims):
    return ProviderResponse(json.dumps({"outcome": "answered", "claims": claims}))


def valid_claim():
    return {
        "citation_ids": ["1"],
        "facts": {
            "employee_id": "E002", "attendance_date": "2026-03-12", "check_in": "09:08", "total_hours": 8.5,
        },
    }


@pytest.mark.parametrize("payload", [
    '{"outcome":"answered","outcome":"abstain","claims":[]}',
    '{"outcome":"answered","claims":[{"citation_ids":["1"],"citation_ids":["1"]}]}',
    '{"outcome":"abstain","claims":[]} {}',
    '{"outcome":"abstain","claims":[],"message":"private text"}',
    '{"outcome":"abstain","claims":[{}]}',
    '{"outcome":"answered","claims":[]}',
    '{"outcome":"answered","claims":[{"citation_ids":[1]}]}',
    '{"outcome":"answered","claims":[{"citation_ids":["1"],"confidence":NaN}]}',
    '{"outcome":"answered","claims":[{"citation_ids":["1"],"source_file":"file.csv"}]}',
    '{"outcome":"answered","claims":[{"citation_ids":["1"],"tool_calls":[]}]}',
    '{"outcome":"answered","claims":[{"citation_ids":["1"]}],"confidence":1}',
    'Here is the JSON {"outcome":"abstain","claims":[]}',
    r'{"outcome":"answered","claims":[{"citation_ids":["1\ud800"]}]}',
    r'{"outcome":"answered","claims":[{"citation_ids":["1\u0000"]}]}',
])
def test_strict_json_rejects_malformed_or_extra_output(payload):
    result = result_for(source_only=True)
    issued = prepare_provider_request(result.request, result)
    assert validate_response(ProviderResponse(payload), issued, result) is None


@pytest.mark.parametrize(("field", "value"), [
    ("attendance_date", "2026-03-13"),
    ("attendance_date", "2026-02-30"),
    ("employee_id", "E101"),
    ("employee_id", "E002\u202e"),
    ("check_in", "08:08"),
    ("total_hours", True),
    ("total_hours", "8.5"),
    ("total_hours", 8.6),
    ("department", "invented"),
    ("entity_id", "ENT-SALES"),
])
def test_correct_citation_cannot_ground_incorrect_or_unapproved_fields(field, value):
    result = result_for()
    issued = prepare_provider_request(result.request, result)
    claim = valid_claim()
    claim["facts"][field] = value
    assert validate_response(response_for(claim), issued, result) is None


def test_unknown_id_invalidates_entire_response_and_valid_duplicates_collapse():
    result = result_for()
    issued = prepare_provider_request(result.request, result)
    claim = valid_claim()
    assert validate_response(response_for(claim, {**claim, "citation_ids": ["99"]}), issued, result) is None
    assert validate_response(response_for(claim, claim), issued, result).entries == result.evidence_pack.entries


def test_short_id_cannot_ground_claim_from_a_different_pack():
    tenant_a = result_for()
    tenant_b = result_for(employee="E101", tenant="tenant_b")
    issued_a = prepare_provider_request(tenant_a.request, tenant_a)
    issued_b = prepare_provider_request(tenant_b.request, tenant_b)

    assert validate_response(response_for(valid_claim()), issued_a, tenant_a)
    assert validate_response(response_for(valid_claim()), issued_b, tenant_b) is None
    assert validate_response(response_for(valid_claim()), issued_a, tenant_b) is None



def test_multi_citation_claim_must_support_same_fact_and_all_requested_dates():
    baseline = result_for()
    first = baseline.evidence_pack.entries[0]
    different = replace(first, record_id=8, chunk_id="other", source_page_or_row="row 10", attendance_date="2026-03-13")
    pack = replace(bounded_pack((first, different)), request_id=baseline.request.request_id)
    coverage = replace(baseline.document_coverage, window=("2026-03-12", "2026-03-13"), citation_ids=("1", "2"))
    result = replace(
        baseline, evidence_pack=pack, document_coverage=coverage,
        citations=tuple(packed_citation(entry) for entry in pack.entries),
    )
    issued = prepare_provider_request(result.request, result)
    first_claim = valid_claim()
    second_claim = {
        "citation_ids": ["2"],
        "facts": {**first_claim["facts"], "attendance_date": "2026-03-13"},
    }
    assert validate_response(response_for({**first_claim, "citation_ids": ["1", "2"]}), issued, result) is None
    assert validate_response(response_for(first_claim), issued, result) is None
    assert validate_response(response_for(first_claim, second_claim), issued, result).entries == pack.entries



def test_source_claims_cannot_omit_rows_while_covering_employees_and_dates_independently():
    baseline = result_for(source_only=True)
    first = baseline.evidence_pack.entries[0]
    second = replace(first, record_id=8, employee_id="E003", source_page_or_row="row 10")
    third = replace(second, record_id=9, attendance_date="2026-03-13", source_page_or_row="row 11")
    pack = replace(bounded_pack((first, second, third)), request_id=baseline.request.request_id)
    result = replace(
        baseline, evidence_pack=pack, citations=tuple(packed_citation(entry) for entry in pack.entries),
        document_coverage=replace(
            baseline.document_coverage, employees=("E002", "E003"), window=("2026-03-12", "2026-03-13"),
            citation_ids=("1", "2", "3"),
        ),
    )
    issued = prepare_provider_request(result.request, result)
    assert validate_response(response_for({"citation_ids": ["1", "3"]}), issued, result) is None
    assert validate_response(response_for({"citation_ids": ["1", "2", "3"]}), issued, result)


def test_unknown_presentation_is_rejected():
    result = result_for(source_only=True)
    issued = prepare_provider_request(result.request, result)
    unsupported = replace(issued, task=replace(issued.task, presentation="free_text"))
    assert validate_response(response_for({"citation_ids": ["1"]}), unsupported, result) is None
