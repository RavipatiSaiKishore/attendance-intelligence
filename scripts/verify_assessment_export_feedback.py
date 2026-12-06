"""Verify export parity and feedback lifecycle through a disposable HTTP API."""

import json
import argparse
import secrets
import tempfile
from dataclasses import replace
from io import BytesIO
from pathlib import Path
from uuid import uuid4

from openpyxl import load_workbook
from pypdf import PdfReader
from sqlalchemy import update

from app.audit.store import QueryAuditStore
from app.auth.keys import KeyRegistry, build_registry
from app.domain.models import RequestContext
from app.export.pdf import RECORD_ATTACHMENT
from app.export.records import EXPORT_FIELDS
from app.stores.metadata.models import AttendanceRecordRow
from app.stores.metadata.store import MetadataStore
from scripts.verify_assessment_ingestion import ROOT, running_api

A = {
    "product_id": "attendance_intelligence", "tenant_id": "tenant_a", "entity_id": "ENT-ENG",
    "module": "attendance", "classification": "internal", "role": "hr_admin",
}
B = {**A, "tenant_id": "tenant_b", "entity_id": "ENT-SALES"}
QUESTION = "Show check-in evidence for Arun Mehta on 12 March 2026."
EQUIVALENT = "Find arrival evidence for E002 on 12 March 2026."
ENGINEERING = ROOT / "sample_data/csv/tenant_a_engineering_week.csv"
MEDIA = {
    "json": "application/json",
    "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "pdf": "application/pdf",
}


def key(value):
    return {"X-API-Key": value}


def upload(api, caller, scope, path, *, filename=None):
    result = api.post("/ingest", headers=key(caller), data=scope, files={"file": (filename or path.name, path.read_bytes())})
    assert result.status_code == 200 and result.json()["status"] == "completed", result.text


def export_group(api, caller, scope, filters, *, evidence_dir=None):
    results = {}
    for fmt, media in MEDIA.items():
        body = {**scope, "format": fmt}
        if filters is not None:
            body["filters"] = filters
        response = api.post("/export", headers=key(caller), json=body)
        assert response.status_code == 200 and response.headers["Content-Type"] == media, response.status_code
        assert response.headers["X-Request-ID"]
        if fmt != "json":
            assert response.headers["Content-Disposition"] == f'attachment; filename="attendance.{fmt}"'
        results[fmt] = response
    decoded = results["json"].json()
    rows = decoded["records"]
    expected_entity = filters.get("entity_id", scope["entity_id"]) if filters else scope["entity_id"]
    assert decoded["request_id"] == results["json"].headers["X-Request-ID"]
    assert (decoded["entity_id"], decoded["tenant_id"], decoded["role"]) == (
        expected_entity, scope["tenant_id"], scope["role"],
    )
    assert decoded["record_count"] == len(rows)
    sheet = load_workbook(BytesIO(results["xlsx"].content), read_only=True).active
    excel = list(sheet.values)
    assert excel[2][:2] == ("entity_id", expected_entity)
    assert list(excel[6]) == list(EXPORT_FIELDS)
    assert [dict(zip(EXPORT_FIELDS, values, strict=True)) for values in excel[7:]] == rows
    pdf = PdfReader(BytesIO(results["pdf"].content))
    assert json.loads(pdf.attachments[RECORD_ATTACHMENT][0]) == rows
    visible = "\n".join(page.extract_text() or "" for page in pdf.pages)
    assert f"entity_id: {expected_entity}" in visible
    assert visible.splitlines().count("---") == len(rows)
    assert all(row["source_file"] in visible and row["source_page_or_row"] in visible for row in rows)
    assert all(row["tenant_id"] == scope["tenant_id"] for row in rows)
    for raw in ("kavya.iyer@northwind.example", caller):
        assert raw not in visible and raw not in json.dumps(rows) and raw not in repr(excel)
    if evidence_dir is not None:
        for fmt, response in results.items():
            (evidence_dir / f"finance-export.{fmt}").write_bytes(response.content)
    return rows, {
        "rows": len(rows), "pdf_pages": len(pdf.pages),
        "request_ids": {fmt: response.headers["X-Request-ID"] for fmt, response in results.items()},
    }


def query(api, caller, scope=A, question=QUESTION, *, filters=None):
    body = {**scope, "question": question}
    if filters is not None:
        body["filters"] = filters
    response = api.post("/query", headers=key(caller), json=body)
    assert response.status_code == 200, response.text
    return response.json()


def post_review(api, caller, payload, token, *, path="/feedback", status=200):
    response = api.post(path, headers={**key(caller), "Idempotency-Key": token}, json=payload)
    assert response.status_code == status, response.text
    return response.json()


def assert_applied(audit, result, entities, example, version):
    terminal = audit.read(result["request_id"], RequestContext(**A), entities)[-1]
    assert terminal.payload["feedback"] == {"status": "applied", "example_id": example, "version": version}
    assert terminal.payload["attempt_count"] == 0


def _full_queries(api, a, b):
    engineering = {"entity_id": "ENT-ENG"}
    day = "Who was present on 12 March 2026?"
    present = query(api, a, question=day, filters=engineering)
    assert present["retrieval_mode"] == "structured" and present["present_employee_ids"] == ["E002"]
    average = query(api, a, question="What was the average attendance for 9-13 March 2026?", filters=engineering)
    assert average["retrieval_mode"] == "structured" and (average["attended"], average["expected_days"]) == (8, 10)
    cited = query(api, a)
    assert cited["retrieval_mode"] == "document" and cited["confidence"] > 0
    assert cited["citations"] == [{
        "employee_id": "E002", "attendance_date": "2026-03-12",
        "source_file": ENGINEERING.name, "source_page_or_row": "row 9",
    }]
    hybrid = query(api, a, question=day + " Show source evidence.", filters=engineering)
    assert hybrid["retrieval_mode"] == "hybrid" and hybrid["present_employee_ids"] == ["E002"]
    unavailable = query(api, a, question="Show evidence for E999 on 12 March 2026.")
    assert unavailable["outcome"] == "unavailable" and unavailable["confidence"] == 0 and not unavailable["citations"]
    denied = api.post("/query", headers=key(a), json={**B, "question": day})
    assert denied.status_code == 403 and denied.json()["detail"] == "tenant_mismatch"
    other = query(api, b, B, day)
    assert other["present_employee_ids"] == ["E002", "E101"]
    assert {citation["source_file"] for citation in other["citations"]} == {
        "isolated_tenant_b.csv", "tenant_b_sales_week.csv",
    }
    return {
        "presence": present, "average": average, "source": cited, "hybrid": hybrid,
        "unavailable": unavailable, "cross_tenant_denial": denied.json(),
    }


def _load_rehearsal_samples(api, keys):
    manifest = json.loads((ROOT / "sample_data/expected/canonical_records.json").read_text(encoding="utf-8"))
    jobs = []
    for fixture in manifest["files"]:
        scope = {**fixture["ingest_context"], "role": "hr_admin"}
        path = ROOT / fixture["path"]
        headers = key(keys[scope["tenant_id"]])
        response = api.post("/ingest", headers=headers, data=scope, files={"file": (path.name, path.read_bytes())})
        assert response.status_code == 200 and response.json()["status"] == "completed", response.text
        result = response.json()
        job = api.get(f"/ingest/{result['job_id']}", headers={**headers, **scope})
        assert job.status_code == 200 and job.json()["completion_state"] == "complete", job.text
        assert result["checksum"] == job.json()["checksum"] == fixture["sha256"]
        assert result["record_count"] == job.json()["normalized_record_count"] == fixture["row_count"]
        jobs.append({"file": path.name, **result})
    return jobs


def run(directory, *, full_rehearsal=False, evidence_dir=None):
    keys = {tenant: secrets.token_hex(24) for tenant in ("tenant_a", "tenant_b")}
    a, b = keys.values()
    viewer, narrow = secrets.token_hex(24), secrets.token_hex(24)
    signing_key = secrets.token_hex(32)
    database = f"sqlite:///{(directory / 'assessment.sqlite').as_posix()}"
    defaults = build_registry(a, b, tenant_a_reviewer_id="assessment-reviewer", tenant_b_reviewer_id="other-tenant-reviewer")
    reviewer = defaults.authenticate(a)
    registry = KeyRegistry({
        a: reviewer, b: defaults.authenticate(b),
        viewer: replace(reviewer, key_id="assessment-viewer", role="viewer", feedback_reviewer_id=None),
        narrow: replace(reviewer, key_id="assessment-narrow", entity_ids=frozenset({"ENT-ENG"})),
    })
    with running_api(directory, database, keys, signing_key=signing_key, registry=registry) as (api, health):
        if full_rehearsal:
            assert health["service"] == "up" and health["model_provider"] == "not_configured"
            jobs = _load_rehearsal_samples(api, keys)
        else:
            upload(api, a, A, ENGINEERING)
            upload(api, a, {**A, "entity_id": "ENT-FIN"}, ROOT / "sample_data/xlsx/tenant_a_finance_week.xlsx")
            upload(api, b, B, ROOT / "sample_data/csv/tenant_b_sales_week.csv")
        upload(api, b, B, ENGINEERING, filename="isolated_tenant_b.csv")
        if full_rehearsal:
            walkthrough_queries = _full_queries(api, a, b)
        # Export verification holds the source state fixed across all three requests in each group.
        exports = {}
        for label, caller, scope, filters, expected in (
            ("tenant_a", a, A, None, 33 if full_rehearsal else 20),
            ("finance_date", a, A, {"entity_id": "ENT-FIN", "date": "2026-03-12"}, 2),
            ("empty", a, A, {"date": "2026-01-01"}, 0),
            ("tenant_b", b, B, None, 20),
        ):
            rows, exports[label] = export_group(
                api, caller, scope, filters, evidence_dir=evidence_dir if label == "finance_date" else None,
            )
            assert len(rows) == expected
            if label.startswith("tenant_a") or label == "finance_date":
                assert any(row["sensitive_email"] == "***" for row in rows)
            if label == "tenant_a":
                assert exports[label]["pdf_pages"] > 1
        for extra, status in (
            ({"format": "csv"}, 422), ({"filters": {"date": "2026-02-30"}}, 400),
            ({"filters": {"entity_id": "ENT-SALES"}}, 403), (B, 403),
        ):
            denied = api.post("/export", headers=key(a), json={**A, "format": "pdf", **extra})
            assert denied.status_code == status and "Content-Disposition" not in denied.headers

        baseline = query(api, a)
        body = {
            **A, "query_request_id": baseline["request_id"], "original_response": baseline,
            "feedback": "Put the verified evidence table before the narrative.",
            "ideal_final_output": {"layout": "evidence_first", "claims": [{
                "citation_indexes": [0], "employee_id": "E002", "attendance_date": "2026-03-12", "check_in": "09:08",
            }]},
        }
        first = post_review(api, a, body, "assessment-first")
        example = first["example_id"]
        assert first["status"] == "active" and first["version"] == 1
        receipt = post_review(api, a, body, "assessment-first")
        assert receipt["activation_event_id"] == first["activation_event_id"]
        improved = query(api, a, question=EQUIVALENT)
        assert improved["answer"].startswith("Evidence\n\n") and improved["answer"].endswith(baseline["answer"])
        assert {k: v for k, v in improved.items() if k not in {"answer", "request_id"}} == {
            k: v for k, v in baseline.items() if k not in {"answer", "request_id"}
        }
        isolated = [
            query(api, b, B, EQUIVALENT), query(api, viewer, {**A, "role": "viewer"}, EQUIVALENT),
            query(api, narrow, question=EQUIVALENT),
        ]
        assert all(result["outcome"] == "answered" and not result["answer"].startswith("Evidence\n\n") for result in isolated)
        blocked = post_review(api, b, {**body, **B}, "assessment-blocked", status=404)
        post_review(api, viewer, {**body, "role": "viewer"}, "assessment-no-reviewer", status=403)
        post_review(api, narrow, body, "assessment-narrow", status=404)
        post_review(api, narrow, {**A, "expected_version": 1}, "assessment-narrow-deactivate",
                    path=f"/feedback/{example}/deactivate", status=404)
        second = post_review(api, a, {**body, "expected_version": 1}, "assessment-second")
        assert second["version"] == 2
        post_review(api, a, {**body, "expected_version": 1}, "assessment-stale", status=409)

    store = MetadataStore(database, initialize=False)
    audit = QueryAuditStore(store.engine)
    try:
        assert_applied(audit, improved, reviewer.entity_ids, example, 1)
        with running_api(directory, database, keys, signing_key=signing_key, registry=registry) as (api, _):
            restored = query(api, a, question=EQUIVALENT)
            assert_applied(audit, restored, reviewer.entity_ids, example, 2)
            off = post_review(api, a, {**A, "expected_version": 2}, "assessment-off",
                              path=f"/feedback/{example}/deactivate")
            assert off["active_version"] is None
            default = query(api, a, question=EQUIVALENT)
            assert not default["answer"].startswith("Evidence\n\n")
            back = post_review(api, a, {**A, "expected_version": 0, "target_version": 1}, "assessment-back",
                               path=f"/feedback/{example}/rollback")
            reapplied = query(api, a, question=EQUIVALENT)
            assert_applied(audit, reapplied, reviewer.entity_ids, example, 1)
            with store._session() as session:
                session.execute(update(AttendanceRecordRow).where(
                    AttendanceRecordRow.tenant_id == "tenant_a", AttendanceRecordRow.employee_id == "E002",
                    AttendanceRecordRow.attendance_date == "2026-03-12",
                ).values(classification="restricted"))
            changed = query(api, a, question=EQUIVALENT)
            assert changed["outcome"] == "unavailable" and not changed["citations"]
            post_review(api, a, {**A, "expected_version": 1}, "assessment-off-with-changed-source",
                        path=f"/feedback/{example}/deactivate")
            rejected = post_review(api, a, {**A, "expected_version": 0, "target_version": 1}, "assessment-stale-source",
                                   path=f"/feedback/{example}/rollback", status=409)
            assert rejected["detail"] == "feedback_evidence_changed"
    finally:
        store.engine.dispose()
    report = {
        "exports": exports, "example_id": example,
        "feedback_request_ids": {
            "baseline": baseline["request_id"], "activation_v1": first["request_id"],
            "applied_v1": improved["request_id"], "cross_tenant_denial": blocked["request_id"],
            "activation_v2": second["request_id"], "restart_v2": restored["request_id"],
            "deactivation": off["request_id"], "default": default["request_id"],
            "rollback": back["request_id"], "restored_v1": reapplied["request_id"],
            "revoked_evidence": changed["request_id"], "stale_rollback": rejected["request_id"],
        },
    }
    if full_rehearsal:
        report.update({
            "health": health, "ingestion_jobs": jobs, "queries": walkthrough_queries,
            "feedback_outputs": {"baseline": baseline, "improved": improved, "after_rollback": reapplied},
        })
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--full-rehearsal", action="store_true", help="Load all samples and verify all query routes before export.")
    parser.add_argument("--evidence-dir", type=Path, help="Create a new directory for the synthetic transcript and sample exports.")
    options = parser.parse_args()
    evidence = options.evidence_dir.resolve() if options.evidence_dir is not None else None
    if evidence is not None:
        evidence.mkdir()
    with tempfile.TemporaryDirectory(prefix="attendance-export-feedback-") as temporary:
        report = json.dumps(run(Path(temporary), full_rehearsal=options.full_rehearsal, evidence_dir=evidence), indent=2)
    if evidence is not None:
        (evidence / "walkthrough.json").write_text(report + "\n", encoding="utf-8")
    print(report)


if __name__ == "__main__":
    main()
