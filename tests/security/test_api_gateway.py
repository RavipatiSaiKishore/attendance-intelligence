"""The gateway rejects a bad key before ingest, and a second upload does not add rows."""

import json
import logging
from pathlib import Path

import httpx
from fastapi.testclient import TestClient
from pydantic import SecretStr

from app.auth.keys import Caller, KeyRegistry, build_registry
from app.domain.models import AttendanceRecord, RequestContext
from app.main import create_app
from app.stores.metadata.store import MetadataStore

ROOT = Path(__file__).resolve().parents[2]
ENGINEERING = ROOT / "sample_data" / "csv" / "tenant_a_engineering_week.csv"
TENANT_A_KEY = "gateway-test-tenant-a"
TENANT_B_KEY = "gateway-test-tenant-b"


def client() -> tuple[TestClient, MetadataStore]:
    store = MetadataStore("sqlite:///:memory:")
    app = create_app(store=store, registry=build_registry(TENANT_A_KEY, TENANT_B_KEY))
    return TestClient(app), store


def scope(tenant_id: str = "tenant_a", entity_id: str = "ENT-ENG") -> dict[str, str]:
    return {
        "product_id": "attendance_intelligence",
        "tenant_id": tenant_id,
        "entity_id": entity_id,
        "module": "attendance",
        "role": "hr_admin",
        "classification": "internal",
    }


def test_intent_provider_gets_only_task_words_and_leaves_scoped_audit(monkeypatch) -> None:
    api, _ = client()
    api.app.state.groq_api_key = SecretStr("test-groq-key")
    sent = []

    def respond(outbound):
        sent.append(json.loads(outbound.content)["messages"][-1]["content"])
        if len(sent) == 2:
            raise httpx.ReadTimeout("simulated timeout")
        return httpx.Response(
            200, json={"choices": [{"finish_reason": "stop", "message": {
                "role": "assistant", "content": '{"operation":"work_from_home"}'}}],
                "usage": {"prompt_tokens": 22, "completion_tokens": 5}},
        )

    original_client = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda **kwargs: original_client(transport=httpx.MockTransport(respond), **kwargs))
    body = {**scope(), "question": "Did Priya Nair telecommute on 18 March 2026? E002 priya@example.test"}
    headers = {"X-API-Key": TENANT_A_KEY}
    assert api.request("POST", "/query/intent", json={**body, "tenant_id": "tenant_b"}, headers=headers).status_code == 403
    assert sent == []
    for operation, outcome in (("work_from_home", "classified"), ("other", "provider_unavailable")):
        response = api.request("POST", "/query/intent", json=body, headers=headers)
        assert response.json() == {"operation": operation}
        assert sent[-1] == "did [detail] telecommute on [detail]"
        events = api.app.state.query_audit.read(
            response.headers["X-Request-ID"], RequestContext(**scope()), api.app.state.registry.authenticate(TENANT_A_KEY).entity_ids,
        )
        assert [event.event_type for event in events] == ["start", "terminal"]
        assert events[-1].payload["outcome"] == outcome
        assert events[-1].payload["operation"] == operation
        assert events[-1].payload["operational"]["counts"]["groq_hint_http_attempts"] == 1
        if outcome == "classified":
            assert events[-1].payload["operational"]["token_usage"]["groq_hint_prompt_tokens"] == 22
        assert "priya" not in str(events).lower()


def test_health_is_open_and_query_without_a_key_does_not_answer(monkeypatch) -> None:
    api, _store = client()

    def fail_if_called(*_args, **_kwargs):
        raise AssertionError("answer_question must not run")

    monkeypatch.setattr("app.orchestration.route.answer_question", fail_if_called)
    health = api.get("/health")
    denied = api.post("/query")

    assert health.status_code == 200
    assert health.json()["service"] == "up"
    assert denied.status_code == 401
    assert denied.json()["detail"] == "missing_key"
    assert denied.json()["request_id"] == denied.headers["X-Request-ID"]
    assert denied.headers["X-Request-ID"]
    assert TENANT_A_KEY not in denied.text


def test_second_upload_stays_unchanged_and_other_tenant_cannot_see_the_job() -> None:
    api, store = client()
    headers = {"X-API-Key": TENANT_A_KEY}

    def upload() -> dict:
        with ENGINEERING.open("rb") as handle:
            response = api.post(
                "/ingest",
                headers=headers,
                files={"file": ("tenant_a_engineering_week.csv", handle, "text/csv")},
                data=scope(),
            )
        assert response.status_code == 200, response.text
        assert TENANT_A_KEY not in response.text
        return response.json()

    first = upload()
    second = upload()
    tenant_a = RequestContext(
        product_id="attendance_intelligence",
        tenant_id="tenant_a",
        entity_id="ENT-ENG",
        module="attendance",
        role="hr_admin",
        classification="internal",
    )
    hidden = api.get(
        f"/ingest/{first['job_id']}",
        headers={
            "X-API-Key": TENANT_B_KEY,
            "product_id": "attendance_intelligence",
            "tenant_id": "tenant_b",
            "entity_id": "ENT-SALES",
            "module": "attendance",
            "role": "hr_admin",
            "classification": "internal",
        },
    )

    assert first["status"] == "completed"
    assert first["record_count"] == 10
    assert first["validation_result"] == "valid"
    assert second["status"] == "unchanged"
    assert second["record_count"] == 10
    assert store.count_records(tenant_a) == 10
    assert hidden.status_code == 404
    assert hidden.json()["detail"] == "job_not_found"


def query_body(
    question: str,
    tenant_id: str = "tenant_a",
    entity_id: str = "ENT-ENG",
    filters: dict[str, str] | None = None,
) -> dict:
    body = {"question": question, **scope(tenant_id, entity_id)}
    if filters is not None:
        body["filters"] = filters
    return body


def upload(api: TestClient, path: Path, tenant_id: str, entity_id: str, api_key: str) -> None:
    with path.open("rb") as handle:
        response = api.post(
            "/ingest",
            headers={"X-API-Key": api_key},
            files={"file": (path.name, handle, "application/octet-stream")},
            data=scope(tenant_id, entity_id),
        )
    assert response.status_code == 200, response.text


def load_both_tenants(api: TestClient) -> None:
    uploads = [
        ("sample_data/csv/tenant_a_engineering_week.csv", "tenant_a", "ENT-ENG", TENANT_A_KEY),
        ("sample_data/xlsx/tenant_a_finance_week.xlsx", "tenant_a", "ENT-FIN", TENANT_A_KEY),
        ("sample_data/docx/tenant_a_people_ops_week.docx", "tenant_a", "ENT-HR", TENANT_A_KEY),
        ("sample_data/pdf/tenant_a_facilities_week.pdf", "tenant_a", "ENT-FAC", TENANT_A_KEY),
        ("sample_data/csv/tenant_b_sales_week.csv", "tenant_b", "ENT-SALES", TENANT_B_KEY),
    ]
    for relative, tenant_id, entity_id, api_key in uploads:
        upload(api, ROOT / relative, tenant_id, entity_id, api_key)


def test_march_12_answers_stay_inside_the_callers_tenant(monkeypatch) -> None:
    api, _store = client()
    load_both_tenants(api)

    def fail_if_called(*_args, **_kwargs):
        raise AssertionError("answer_question must not run")

    tenant_a = api.post(
        "/query",
        headers={"X-API-Key": TENANT_A_KEY},
        json=query_body("Who was present on 12 March 2026?"),
    )
    tenant_b = api.post(
        "/query",
        headers={"X-API-Key": TENANT_B_KEY},
        json=query_body("Who was present on 12 March 2026?", "tenant_b", "ENT-SALES"),
    )
    missing = api.post(
        "/query",
        headers={"X-API-Key": TENANT_A_KEY},
        json=query_body("Who was present on 1 January 2026?"),
    )
    monkeypatch.setattr("app.orchestration.route.answer_question", fail_if_called)
    rejected = api.post(
        "/query",
        headers={"X-API-Key": TENANT_A_KEY},
        json=query_body("Who was present on 12 March 2026?", "tenant_b", "ENT-SALES"),
    )

    assert tenant_a.status_code == 200, tenant_a.text
    assert tenant_a.json()["outcome"] == "answered"
    assert tenant_a.json()["retrieval_mode"] == "structured"
    assert tenant_a.json()["present_employee_ids"] == ["E002", "E003", "E005", "E006"]
    assert {item["employee_id"] for item in tenant_a.json()["citations"]} == {
        "E002",
        "E003",
        "E005",
        "E006",
    }
    assert tenant_a.json()["tenant_id"] == "tenant_a"
    assert tenant_a.json()["entity_id"] == "ENT-ENG"
    assert tenant_a.json()["role"] == "hr_admin"
    assert tenant_a.json()["request_id"] == tenant_a.headers["X-Request-ID"]
    assert TENANT_A_KEY not in tenant_a.text

    assert tenant_b.status_code == 200, tenant_b.text
    assert tenant_b.json()["present_employee_ids"] == ["E101"]
    assert tenant_b.json()["tenant_id"] == "tenant_b"
    assert "E002" not in tenant_b.text

    assert missing.status_code == 200, missing.text
    assert missing.json()["outcome"] == "unavailable"
    assert missing.json()["citations"] == []
    assert missing.json()["confidence"] == 0
    assert missing.json()["present_employee_ids"] == []

    assert rejected.status_code == 403
    assert rejected.json()["detail"] == "tenant_mismatch"
    assert TENANT_A_KEY not in rejected.text


def test_filters_narrow_the_question_and_cannot_grant_an_entity(monkeypatch) -> None:
    api, _store = client()
    load_both_tenants(api)
    narrowed = api.post(
        "/query",
        headers={"X-API-Key": TENANT_A_KEY},
        json=query_body(
            "Who was present on 12 March 2026?",
            filters={"entity_id": "ENT-ENG", "date": "2026-03-12"},
        ),
    )

    def fail_if_called(*_args, **_kwargs):
        raise AssertionError("answer_question must not run")

    monkeypatch.setattr("app.orchestration.route.answer_question", fail_if_called)
    denied = api.post(
        "/query",
        headers={"X-API-Key": TENANT_A_KEY},
        json=query_body(
            "Who was present on 12 March 2026?",
            filters={"entity_id": "ENT-SALES"},
        ),
    )
    bad_date = api.post(
        "/query",
        headers={"X-API-Key": TENANT_A_KEY},
        json=query_body(
            "Who was present on 12 March 2026?",
            filters={"date": "not-a-date"},
        ),
    )

    assert narrowed.status_code == 200, narrowed.text
    assert narrowed.json()["present_employee_ids"] == ["E002"]
    assert narrowed.json()["entity_id"] == "ENT-ENG"
    assert denied.status_code == 403
    assert denied.json()["detail"] == "entity_not_allowed"
    assert bad_date.status_code == 400
    assert bad_date.json()["detail"] == "invalid_date"
    assert TENANT_A_KEY not in denied.text
    assert TENANT_A_KEY not in bad_date.text


def test_openapi_file_documents_the_routes() -> None:
    saved = json.loads((ROOT / "docs" / "openapi" / "openapi.json").read_text(encoding="utf-8"))
    live = create_app(
        store=MetadataStore("sqlite:///:memory:"),
        registry=build_registry(TENANT_A_KEY, TENANT_B_KEY),
    ).openapi()

    assert saved == live
    assert set(saved["paths"]) == {
        "/health", "/ingest", "/ingest/{job_id}", "/query", "/export", "/feedback",
        "/feedback/{example_id}", "/feedback/{example_id}/deactivate", "/feedback/{example_id}/rollback",
        "/query/intent",
    }
    feedback = saved["paths"]["/feedback"]["post"]
    assert {"ApiKey": []} in feedback["security"]
    assert {"401", "403", "404", "409", "413", "415", "422", "503"} <= set(feedback["responses"])
    for operation in ("deactivate", "rollback"):
        lifecycle = saved["paths"][f"/feedback/{{example_id}}/{operation}"]["post"]
        assert {"ApiKey": []} in lifecycle["security"]
        assert {"401", "403", "404", "409", "413", "415", "422", "503"} <= set(lifecycle["responses"])
    assert saved["components"]["securitySchemes"]["ApiKey"]["name"] == "X-API-Key"
    assert "security" not in saved["paths"]["/health"]["get"]
    for path in ("/ingest", "/query", "/export"):
        operation = saved["paths"][path]["post"]
        assert {"ApiKey": []} in operation["security"]
        assert {"401", "403", "400"} <= set(operation["responses"])
    status = saved["paths"]["/ingest/{job_id}"]["get"]
    assert {"ApiKey": []} in status["security"]
    assert {"401", "403", "404"} <= set(status["responses"])


def test_cross_tenant_body_is_rejected_before_ingest() -> None:
    api, store = client()
    with ENGINEERING.open("rb") as handle:
        response = api.post(
            "/ingest",
            headers={"X-API-Key": TENANT_A_KEY},
            files={"file": ("tenant_a_engineering_week.csv", handle, "text/csv")},
            data=scope(tenant_id="tenant_b", entity_id="ENT-SALES"),
        )
    tenant_a = RequestContext(
        product_id="attendance_intelligence",
        tenant_id="tenant_a",
        entity_id="ENT-ENG",
        module="attendance",
        role="hr_admin",
        classification="internal",
    )

    assert response.status_code == 403
    assert response.json()["detail"] == "tenant_mismatch"
    assert store.count_records(tenant_a) == 0
    assert TENANT_A_KEY not in response.text


def test_unknown_key_is_rejected_before_query_or_ingest(monkeypatch) -> None:
    api, store = client()
    unknown = "not-a-known-demo-key"

    def fail_if_called(*_args, **_kwargs):
        raise AssertionError("protected work must not run")

    monkeypatch.setattr("app.orchestration.route.answer_question", fail_if_called)
    monkeypatch.setattr("app.api.routes.ingest.ingest_file", fail_if_called)
    asked = api.post(
        "/query",
        headers={"X-API-Key": unknown},
        json=query_body("Who was present on 12 March 2026?"),
    )
    with ENGINEERING.open("rb") as handle:
        uploaded = api.post(
            "/ingest",
            headers={"X-API-Key": unknown},
            files={"file": ("tenant_a_engineering_week.csv", handle, "text/csv")},
            data=scope(),
        )

    assert asked.status_code == 401
    assert asked.json()["detail"] == "unknown_key"
    assert uploaded.status_code == 401
    assert uploaded.json()["detail"] == "unknown_key"
    assert store.count_records(_tenant_a()) == 0
    assert unknown not in asked.text
    assert unknown not in uploaded.text


def test_tenant_a_cannot_name_the_sales_entity(monkeypatch) -> None:
    api, store = client()

    def fail_if_called(*_args, **_kwargs):
        raise AssertionError("ingest_file must not run")

    monkeypatch.setattr("app.api.routes.ingest.ingest_file", fail_if_called)
    with ENGINEERING.open("rb") as handle:
        response = api.post(
            "/ingest",
            headers={"X-API-Key": TENANT_A_KEY},
            files={"file": ("tenant_a_engineering_week.csv", handle, "text/csv")},
            data=scope(entity_id="ENT-SALES"),
        )

    assert response.status_code == 403
    assert response.json()["detail"] == "entity_not_allowed"
    assert store.count_records(_tenant_a()) == 0
    assert TENANT_A_KEY not in response.text


def test_missing_module_is_rejected_before_ingest(monkeypatch) -> None:
    api, store = client()
    submitted = scope()
    del submitted["module"]

    def fail_if_called(*_args, **_kwargs):
        raise AssertionError("ingest_file must not run")

    monkeypatch.setattr("app.api.routes.ingest.ingest_file", fail_if_called)
    with ENGINEERING.open("rb") as handle:
        response = api.post(
            "/ingest",
            headers={"X-API-Key": TENANT_A_KEY},
            files={"file": ("tenant_a_engineering_week.csv", handle, "text/csv")},
            data=submitted,
        )

    assert response.status_code in {400, 403}
    assert response.json()["detail"] == "missing_module"
    assert store.count_records(_tenant_a()) == 0
    assert TENANT_A_KEY not in response.text


def test_error_bodies_and_logs_do_not_contain_the_raw_key(caplog) -> None:
    api, _store = client()
    caplog.set_level(logging.DEBUG)
    with ENGINEERING.open("rb") as handle:
        rejected = api.post(
            "/ingest",
            headers={"X-API-Key": TENANT_A_KEY},
            files={"file": ("notes.txt", handle, "text/plain")},
            data=scope(),
        )

    assert rejected.status_code == 400
    assert "unsupported file type" in rejected.text
    assert TENANT_A_KEY not in rejected.text
    assert TENANT_B_KEY not in rejected.text
    assert TENANT_A_KEY not in caplog.text
    assert TENANT_B_KEY not in caplog.text


def test_validation_errors_and_parent_filenames_do_not_leak_or_escape(caplog) -> None:
    api, store = client()
    caplog.set_level(logging.DEBUG)
    secret = "gateway-test-raw-key-in-body"
    rejected = api.post(
        "/query",
        headers={"X-API-Key": TENANT_A_KEY},
        json={**query_body("Who was present on 12 March 2026?"), secret: "unknown field", "api_key": secret},
    )
    with ENGINEERING.open("rb") as handle:
        escaped = api.post(
            "/ingest",
            headers={"X-API-Key": TENANT_A_KEY},
            files={"file": ("..", handle, "text/csv")},
            data=scope(),
        )

    assert rejected.status_code == 422
    assert secret not in rejected.text
    assert TENANT_A_KEY not in rejected.text
    assert secret not in caplog.text
    assert escaped.status_code == 400
    assert store.count_records(_tenant_a()) == 0


def test_query_stays_inside_the_key_entities_and_classification() -> None:
    store = MetadataStore("sqlite:///:memory:")
    wide = TestClient(create_app(store=store, registry=build_registry(TENANT_A_KEY, TENANT_B_KEY)))
    load_both_tenants(wide)
    store.save_document(
        _tenant_a().model_copy(update={"classification": "confidential"}),
        source_file="confidential.csv",
        checksum="confidential-row",
        records=[_confidential_present()],
    )
    narrow = TestClient(
        create_app(
            store=store,
            registry=KeyRegistry(
                {
                    "gateway-test-eng-only": Caller(
                        key_id="eng-only",
                        product_id="attendance_intelligence",
                        tenant_id="tenant_a",
                        role="hr_admin",
                        entity_ids=frozenset({"ENT-ENG"}),
                        classification="internal",
                    )
                }
            ),
        )
    )
    response = narrow.post(
        "/query",
        headers={"X-API-Key": "gateway-test-eng-only"},
        json=query_body("Who was present on 12 March 2026?"),
    )

    assert response.status_code == 200, response.text
    assert "E002" in response.json()["present_employee_ids"]
    assert "E005" not in response.json()["present_employee_ids"]
    assert "E777" not in response.json()["present_employee_ids"]


def _confidential_present() -> AttendanceRecord:
    return AttendanceRecord(
        attendance_date="2026-03-12",
        employee_id="E777",
        employee_name="Hidden Example",
        department="Engineering",
        entity_id="ENT-ENG",
        status="present",
        check_in="09:00",
        check_out="17:00",
        total_hours=8,
        source_file="confidential.csv",
        source_page_or_row="row 2",
        extraction_confidence=1,
        review_status="accepted",
        product_id="attendance_intelligence",
        tenant_id="tenant_a",
        module="attendance",
        classification="confidential",
    )


def _tenant_a() -> RequestContext:
    return RequestContext(
        product_id="attendance_intelligence",
        tenant_id="tenant_a",
        entity_id="ENT-ENG",
        module="attendance",
        role="hr_admin",
        classification="internal",
    )


def test_upload_size_and_unsafe_filename_are_rejected_before_indexing(monkeypatch):
    api, store = client()
    monkeypatch.setattr("app.api.routes.ingest.MAX_UPLOAD_BYTES", 20)
    response = api.post("/ingest", headers={"X-API-Key": TENANT_A_KEY}, data=scope(),
                        files={"file": ("sample.csv", ENGINEERING.read_bytes(), "text/csv")})
    assert response.status_code == 413
    assert response.json()["detail"] == "attendance_upload_too_large"
    response = api.post("/ingest", headers={"X-API-Key": TENANT_A_KEY}, data=scope(),
                        files={"file": ("CON.csv", b"test", "text/csv")})
    assert response.status_code == 400
    assert store.count_records(RequestContext(**scope())) == 0
    api.close()


def test_ocr_resource_failure_has_retryable_job_and_no_partial_evidence(monkeypatch):
    api, store = client()
    def fail(_):
        raise MemoryError("private internal allocation error")
    monkeypatch.setattr("app.ingestion.ocr.scan._read", fail)
    path = ROOT / "sample_data/images/tenant_a_reception_12mar2026.png"
    with path.open("rb") as source:
        response = api.post("/ingest", headers={"X-API-Key": TENANT_A_KEY}, data=scope(),
                            files={"file": (path.name, source, "image/png")})
    assert response.status_code == 503 and "private internal" not in response.text
    job_id = response.json()["job_id"]
    status = api.get(f"/ingest/{job_id}", headers={**scope(), "X-API-Key": TENANT_A_KEY})
    assert status.status_code == 200 and status.json()["status"] == "failed"
    assert store.count_records(RequestContext(**scope())) == 0
    api.close()
