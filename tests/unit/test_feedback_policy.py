"""Feedback fingerprinting, attestation, and safe rendering contracts."""

from dataclasses import replace

import pytest
from pydantic import ValidationError

from app.api.routes.feedback import IdealOutput
from app.audit.attestation import ResponseAttestations
from app.auth.keys import AuthSettings
from app.feedback import _evidence_first
from app.retrieval.contracts import Citation, DocumentCoverage, RetrievalRequest, RetrievalResult, RetrievalScope


def _result():
    scope = RetrievalScope(
        product_id="attendance_intelligence", tenant_id="tenant_a", entity_id="ENT-ENG",
        module="attendance", role="hr_admin", classification="internal",
    )
    request = RetrievalRequest(
        "a-request", scope, frozenset({"ENT-ENG", "ENT-FIN"}),
        "Show check-in evidence for Arun Mehta on 12 March 2026.", "document",
    )
    citation = Citation(
        source_file="rows|[link](https://example.invalid)<tag>.csv", source_page_or_row="row 9",
        employee_id="E002", attendance_date="2026-03-12",
    )
    return RetrievalResult(
        request, "document", "answered", "Trusted narrative.", 0.6, (citation,),
        document_coverage=DocumentCoverage(("check_in",), ("E002",), (), ("2026-03-12", "2026-03-12"), ("1",)),
    )


def _attestations(active, keys):
    return ResponseAttestations(AuthSettings(
        _env_file=None, feedback_attestation_active_key=active, feedback_attestation_keys=keys,
    ))


def test_attestation_is_canonical_and_binds_request_scope_and_grants():
    keys = {"first": "01" * 32, "second": "02" * 32}
    signed = _attestations("first", keys)
    result = _result()
    response = {"request_id": result.request.request_id, "answer": result.answer}
    evidence = signed.issue(response, result)["response_attestation"]
    scope, entities = result.request.scope, result.request.effective_entities
    rotated = _attestations("second", keys)
    assert rotated.verify(evidence, dict(reversed(list(response.items()))), scope, entities)
    assert not rotated.verify(evidence, {**response, "request_id": "b-request"}, scope, entities)
    assert not rotated.verify(evidence, response, scope.model_copy(update={"role": "viewer"}), entities)
    assert not rotated.verify(evidence, response, scope, {"ENT-ENG"})
    assert not _attestations("second", {"second": keys["second"]}).can_verify(evidence)


def test_intent_equivalence_preserves_field_filter_and_extra_qualifier_distinctions():
    attestation = _attestations("first", {"first": "01" * 32})
    base = _result()
    original = attestation.intents(base)[0]
    equivalent = replace(base, request=replace(
        base.request, question="Find arrival evidence for E002 on 12 March 2026.",
    ))
    assert attestation.intents(equivalent)[0] == original
    variants = (
        replace(base, request=replace(base.request, entity_filter="ENT-ENG")),
        replace(base, request=replace(base.request, question=base.request.question + " Engineering only.")),
        replace(base, document_coverage=replace(base.document_coverage, fields=("check_out",))),
        replace(base, document_coverage=replace(base.document_coverage, employees=("E003",))),
    )
    assert all(attestation.intents(variant)[0] != original for variant in variants)


def test_evidence_table_escapes_untrusted_source_syntax_and_preserves_response_facts():
    base = _result()
    rendered = _evidence_first(base, [{
        "employee_id": "E002", "attendance_date": "2026-03-12", "check_in": "09:08",
    }])
    table = rendered.answer.removesuffix(base.answer)
    assert "rows&#124;&#91;link&#93;" in table and "&#60;tag&#62;" in table
    assert "https://" not in table and "<tag>" not in table
    assert rendered.answer.endswith(base.answer)
    assert replace(rendered, answer=base.answer) == base


@pytest.mark.parametrize("overrides", [
    {"citation_indexes": [True]}, {"citation_indexes": [512]}, {"citation_indexes": list(range(17))},
    {"confidence": 1.0}, {"tool_calls": [{"name": "export"}]}, {"check_in": "https://example.invalid"},
])
def test_ideal_claim_rejects_coercion_excess_citations_and_extra_fields(overrides):
    claim = {"employee_id": "E002", "attendance_date": "2026-03-12", "citation_indexes": [0]}
    with pytest.raises(ValidationError):
        IdealOutput.model_validate({"layout": "evidence_first", "claims": [{**claim, **overrides}]})
