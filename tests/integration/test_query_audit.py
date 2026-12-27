"""Durable query decision audit and fail-closed API behavior."""

import json
import logging
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from qdrant_client import QdrantClient
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.routes import query as query_route
from app.audit.store import AuditUnavailable, QueryAuditStore
from app.auth.keys import build_registry
from app.generation.contracts import ProviderResponse, TransientProviderFailure
from app.generation.providers import DeterministicProvider
from app.main import create_app
from app.retrieval.contracts import RetrievalRequest, RetrievalScope
from app.stores.cache.search_cache import MemorySearchCache
from app.stores.metadata.errors import MetadataUnavailable
from app.stores.metadata.models import QueryAuditEventRow
from app.stores.metadata.store import MetadataStore
from app.stores.vector.index import VectorIndex

SAMPLE = Path(__file__).resolve().parents[2] / "sample_data/csv/tenant_a_engineering_week.csv"
KEY = "audit-demo-credential"
SECRET = "private@email.example"
SCOPE = RetrievalScope(
    product_id="attendance_intelligence", tenant_id="tenant_a", entity_id="ENT-ENG",
    module="attendance", role="hr_admin", classification="internal",
)
ENTITIES = frozenset({"ENT-ENG", "ENT-FIN", "ENT-HR", "ENT-FAC", "ENT-REC"})
QUESTION = "Show check-in evidence for E002 on 12 March 2026."


class Provider(DeterministicProvider):
    def __init__(self, error=None, response=None):
        self.calls = 0
        self.error = error
        self.response = response
        self.before_return = None

    def generate(self, request):
        self.calls += 1
        if self.before_return is not None:
            self.before_return()
        if self.error is not None:
            raise self.error
        return self.response if self.response is not None else super().generate(request)


def setup_api(tmp_path, provider=None, secondary=None):
    database_url = f"sqlite:///{(tmp_path / 'audit.sqlite').as_posix()}"
    store = MetadataStore(database_url)
    api = TestClient(create_app(
        store=store, registry=build_registry(KEY, "audit-tenant-b"),
        search_cache=MemorySearchCache(), vector_index=VectorIndex(QdrantClient(location=":memory:")),
        generation_provider=provider, generation_secondary_provider=secondary,
    ))
    with SAMPLE.open("rb") as sample:
        saved = api.post(
            "/ingest", headers={"X-API-Key": KEY}, data=SCOPE.model_dump(),
            files={"file": (SAMPLE.name, sample, "text/csv")},
        )
    assert saved.status_code == 200 and saved.json()["status"] == "completed", saved.text
    return api, store, api.app.state.query_audit, database_url


def ask(api, question=QUESTION):
    return api.post("/query", headers={"X-API-Key": KEY}, json={**SCOPE.model_dump(), "question": question})


def audited(audit, response):
    return audit.read(response.headers["X-Request-ID"], SCOPE, ENTITIES)


def test_start_is_committed_before_dispatch_and_terminal_survives_app_restart(tmp_path):
    provider = Provider()
    api, store, audit, database_url = setup_api(tmp_path, provider)
    starts_seen = []

    def see_committed_start():
        with Session(store.engine) as session:
            rows = list(session.scalars(select(QueryAuditEventRow)))
            assert [row.event_type for row in rows] == ["start"]
            starts_seen.extend(row.request_id for row in rows)

    provider.before_return = see_committed_start
    response = ask(api)
    assert response.status_code == 200, response.text
    assert starts_seen == [response.headers["X-Request-ID"]]
    assert "check-in" in response.json()["answer"]
    original_events = audited(audit, response)
    api.close()
    store.engine.dispose()
    restarted = create_app(
        store=MetadataStore(database_url), registry=build_registry(KEY, "audit-tenant-b"),
        search_cache=MemorySearchCache(), vector_index=VectorIndex(QdrantClient(location=":memory:")),
    )
    reopened = restarted.state.query_audit
    start, terminal = audited(reopened, response)
    assert start.occurred_at <= terminal.occurred_at
    assert start.payload["prompt_version"] == "attendance-v1"
    payload = terminal.payload
    assert start.payload["validation_version"] == payload["validation_version"] == "claims-v3"
    assert payload["validation_reason"] == "accepted"
    assert payload["rendering"] == "generated"
    assert payload["outcome"] == "answered"
    assert payload["attempt_count"] == provider.calls == 1
    assert payload["fallback"] is None
    assert payload["public_sources"] == payload["packed_sources"]
    assert payload["public_sources"][0]["record_id"] is not None
    assert payload["provider_attempts"][0]["model_ref"] == "test-provider"
    assert response.json()["citations"][0]["source_page_or_row"] == "row 9"
    assert not reopened.read(response.headers["X-Request-ID"], SCOPE, {"ENT-ENG"})
    assert not reopened.read(
        response.headers["X-Request-ID"], SCOPE.model_copy(update={"tenant_id": "tenant_b"}), ENTITIES,
    )
    assert original_events == (start, terminal)


@pytest.mark.parametrize(("text", "reason"), [
    ("not json " + SECRET, "invalid_schema"),
    ('{"outcome":"abstain","claims":[]}', "abstained"),
    ('{"outcome":"answered","claims":[{"citation_ids":["9"],"facts":{"employee_id":"E002","attendance_date":"2026-03-12","check_in":"09:08"}}]}', "unknown_citation"),
    ('{"outcome":"answered","claims":[{"citation_ids":["1"],"facts":{"employee_id":"E002","attendance_date":"2026-03-13","check_in":"09:08"}}]}', "unsupported_claim"),
])
def test_invalid_or_abstaining_provider_records_fixed_reason_and_verified_fallback(tmp_path, text, reason):
    provider = Provider(response=ProviderResponse(text))
    api, _, audit, _ = setup_api(tmp_path, provider)
    response = ask(api)
    assert response.status_code == 200, response.text
    assert response.json()["outcome"] == "answered"
    assert "Check-in 09:08" in response.json()["answer"]
    start, terminal = audited(audit, response)
    assert terminal.payload["validation_reason"] == reason
    assert terminal.payload["fallback"] == "validation_failed"
    assert terminal.payload["rendering"] == "deterministic"
    assert terminal.payload["confidence"] == response.json()["confidence"]
    assert terminal.payload["public_sources"] == start.payload["packed_sources"]
    for protected in (KEY, SECRET, QUESTION, "09:08"):
        assert protected not in json.dumps((start.payload, terminal.payload))


def test_failover_records_both_attempts_and_final_provider(tmp_path):
    primary = Provider(error=TransientProviderFailure("private provider endpoint"))
    secondary = Provider()
    api, _, audit, _ = setup_api(tmp_path, primary, secondary)
    response = ask(api)
    assert response.status_code == 200, response.text
    start, terminal = audited(audit, response)
    assert terminal.payload["attempt_count"] == 2
    assert [(item["slot"], item["status"]) for item in terminal.payload["provider_attempts"]] == [
        ("primary", "unavailable"), ("secondary", "ready"),
    ]
    assert [item["slot"] for item in start.payload["configured_targets"]] == ["primary", "secondary"]
    assert terminal.payload["rendering"] == "generated"
    assert "private provider endpoint" not in json.dumps(terminal.payload)


def test_audit_start_failure_prevents_dispatch_and_logs_only_correlation(tmp_path, monkeypatch, caplog):
    provider = Provider()
    api, _, audit, _ = setup_api(tmp_path, provider)
    caplog.set_level(logging.WARNING, logger="attendance.audit")

    def unavailable(*args):
        raise AuditUnavailable()

    monkeypatch.setattr(audit, "append", unavailable)
    response = ask(api)
    assert response.status_code == 503, response.text
    assert response.json() == {
        "detail": "query_audit_unavailable", "request_id": response.headers["X-Request-ID"],
    }
    assert provider.calls == 0
    assert response.headers["X-Request-ID"] in caplog.text
    assert KEY not in caplog.text and QUESTION not in caplog.text


def test_terminal_failure_withholds_answer_and_allows_idempotent_recovery(tmp_path, monkeypatch):
    provider = Provider()
    api, _, audit, _ = setup_api(tmp_path, provider)
    append = audit.append

    def fail_terminal(request, event_type, payload):
        if event_type == "terminal":
            raise AuditUnavailable()
        append(request, event_type, payload)

    monkeypatch.setattr(audit, "append", fail_terminal)
    response = ask(api)
    assert response.status_code == 503, response.text
    assert response.json()["detail"] == "query_audit_unavailable"
    assert provider.calls == 1
    assert "answer" not in response.json() and "citations" not in response.json()
    assert [event.event_type for event in audited(audit, response)] == ["start"]

    before = datetime.now(UTC) + timedelta(seconds=1)
    assert audit.interrupted_ids(before) == (response.headers["X-Request-ID"],)
    assert audit.mark_interrupted(before) == 1
    assert audit.mark_interrupted(before) == 0
    assert audited(audit, response)[-1].payload["outcome"] == "interrupted"


def test_authenticated_unavailable_and_metadata_failure_have_terminal_events(tmp_path, monkeypatch):
    api, _, audit, _ = setup_api(tmp_path)
    no_evidence = ask(api, "Show evidence for E002 on 1 January 2026.")
    assert no_evidence.status_code == 200
    [terminal] = audited(audit, no_evidence)
    assert terminal.payload["outcome"] == "unavailable"
    assert terminal.payload["attempt_count"] == 0

    def metadata_outage(*args, **kwargs):
        raise MetadataUnavailable()

    monkeypatch.setattr(query_route, "retrieve", metadata_outage)
    unavailable = ask(api)
    assert unavailable.status_code == 503
    assert unavailable.json()["detail"] == "attendance_metadata_unavailable"
    [failure] = audited(audit, unavailable)
    assert failure.payload["fallback"] == "dependency_failure"
    assert failure.payload["status_code"] == 503


def test_unexpected_provider_error_is_audited_and_sanitized(tmp_path):
    api, _, audit, _ = setup_api(tmp_path, Provider(error=ValueError(SECRET)))
    response = ask(api)
    assert response.status_code == 500
    assert response.json()["detail"] == "internal_server_error"
    assert SECRET not in response.text
    _, terminal = audited(audit, response)
    assert terminal.payload["outcome"] == "error"
    assert terminal.payload["attempt_count"] == 1
    assert terminal.payload["provider_attempts"][0]["status"] == "error"
    assert SECRET not in json.dumps(terminal.payload)


def test_audit_append_is_idempotent_and_conflicts_do_not_change_scope(tmp_path):
    _, _, audit, _ = setup_api(tmp_path)
    request = RetrievalRequest(str(uuid4()), SCOPE, ENTITIES, QUESTION, "document")
    payload = {"outcome": "unavailable"}
    audit.append(request, "terminal", payload)
    audit.append(request, "terminal", payload)
    with pytest.raises(AuditUnavailable):
        audit.append(request, "terminal", {"outcome": "answered"})
    wrong_scope = replace(request, scope=SCOPE.model_copy(update={"tenant_id": "tenant_b"}))
    with pytest.raises(AuditUnavailable):
        audit.append(wrong_scope, "terminal", payload)
    [only] = audit.read(request.request_id, SCOPE, ENTITIES)
    assert only.payload == payload
    assert audit.read(request.request_id, wrong_scope.scope, ENTITIES) == ()


def test_request_local_audit_tracks_cache_and_structured_independence(tmp_path):
    api, _, audit, _ = setup_api(tmp_path, Provider())
    first = audited(audit, ask(api))[-1].payload
    second = audited(audit, ask(api))[-1].payload
    structured = audited(audit, ask(api, "Who was present on 12 March 2026?"))[-1].payload
    assert first["operation"] == "check_in"
    assert first["embedding"]["provider"] == "token_hash"
    assert first["embedding"]["dimension"] == 32
    assert first["initial_retrieval"]["counts"]["embedding_attempts"] == 1
    assert second["initial_retrieval"]["counts"]["vector_cache_hits"] == 1
    assert second["initial_retrieval"]["counts"].get("embedding_attempts", 0) == 0
    assert first["selected_count"] == 1 and first["provider_attempts"][0]["elapsed_ms"] >= 0
    assert structured["operation"] == "present_on" and structured["attempt_count"] == 0
    assert structured["operational"]["counts"].get("vector_search_requests", 0) == 0
    assert QUESTION not in json.dumps(first) and KEY not in json.dumps(first)


def test_exhausted_optional_budget_retains_exact_and_structured_answers(tmp_path, monkeypatch):
    from app.retrieval import telemetry

    provider = Provider()
    api, _, audit, _ = setup_api(tmp_path, provider)
    monkeypatch.setattr(telemetry, "remaining", lambda _: 0)
    response = ask(api)
    assert response.status_code == 200 and "09:08" in response.json()["answer"]
    assert provider.calls == 0
    payload = audited(audit, response)[-1].payload
    assert payload["operational"]["outcomes"]["budget"] == "vector_skipped"
    assert payload["attempt_count"] == 0 and payload["rendering"] == "deterministic"
    structured = ask(api, "Who was present on 12 March 2026?")
    assert structured.json()["outcome"] == "answered"
    assert provider.calls == 0


def test_request_trace_is_isolated_across_concurrent_threads():
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    from app.retrieval import telemetry

    barrier = Barrier(2)
    def run(value):
        with telemetry.query_trace(90):
            telemetry.count("embedding_attempts", value)
            barrier.wait(timeout=5)
            observed = telemetry.snapshot()
        assert telemetry.snapshot() == {}
        return observed["counts"]["embedding_attempts"]
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert list(pool.map(run, [1, 3])) == [1, 3]


def test_rewrite_cannot_dispatch_when_start_audit_is_unavailable(tmp_path, monkeypatch):
    from pydantic import SecretStr

    api, store, audit, _ = setup_api(tmp_path)
    api.app.state.groq_api_key = SecretStr("fixture-key")
    def fail(*args, **kwargs):
        raise AuditUnavailable()
    def unexpected(*args, **kwargs):
        pytest.fail("hosted rewrite dispatched without committed audit")
    monkeypatch.setattr(audit, "append", fail)
    monkeypatch.setattr("app.orchestration.semantic_rewrite.groq_chat", unexpected)
    response = ask(api, "Show evidence of employees carrying out duties from their residence on 9 March 2026")
    assert response.status_code == 503
    assert response.json()["detail"] == "query_audit_unavailable"
