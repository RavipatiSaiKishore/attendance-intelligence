"""Verify assessment query routes and their durable decisions on a disposable API."""

import json
import secrets
import tempfile
from collections import defaultdict
from fractions import Fraction
from pathlib import Path

from app.audit.store import QueryAuditStore
from app.domain.models import RequestContext
from app.stores.metadata.store import MetadataStore
from scripts.verify_assessment_ingestion import ROOT, running_api

DAY = "2026-03-12"
WINDOW = ("2026-03-09", "2026-03-13")
PRESENT = "Who was present on 12 March 2026?"
ATTENDED = {"present", "work_from_home"}
EXPECTED = ATTENDED | {"absent", "leave"}


def run_checks(api, audit, manifest, keys):
    scopes = {}
    for fixture in manifest["files"]:
        if fixture["input_type"] == "scanned_image":
            continue
        scope = {**fixture["ingest_context"], "role": "hr_admin"}
        scopes.setdefault(scope["tenant_id"], scope)
        file = ROOT / fixture["path"]
        response = api.post("/ingest", data=scope, headers={"X-API-Key": keys[scope["tenant_id"]]},
                            files={"file": (file.name, file.read_bytes())})
        assert response.status_code == 200 and response.json()["status"] == "completed"

    rows = [row for row in manifest["records"] if not row["source_file"].endswith(".png")]
    entities = {
        tenant: {
            fixture["ingest_context"]["entity_id"] for fixture in manifest["files"]
            if fixture["ingest_context"]["tenant_id"] == tenant
        }
        for tenant in scopes
    }
    report = {}

    def ask(label, question, tenant="tenant_a", *, filters=None, edits=None, credential=None, denied=None):
        scope = scopes[tenant]
        body = {**scope, "question": question, **(edits or {})}
        if filters is not None:
            body["filters"] = filters
        key = keys[tenant] if credential is None else credential
        response = api.post("/query", json=body, headers={"X-API-Key": key} if key else {})
        request_id = response.headers["X-Request-ID"]
        payload = response.json()
        assert payload["request_id"] == request_id
        events = audit.read(request_id, RequestContext(**scope), entities[tenant])
        if denied is not None:
            assert (response.status_code, payload) == (denied[0], {"detail": denied[1], "request_id": request_id})
            assert not events
            report[label] = {"request_id": request_id, "status": response.status_code, "detail": denied[1]}
            return payload
        assert response.status_code == 200, f"{label}: {response.text}"
        assert (payload["tenant_id"], payload["entity_id"], payload["role"]) == (
            tenant, (filters or {}).get("entity_id", scope["entity_id"]), scope["role"],
        )
        [terminal] = events
        assert terminal.event_type == "terminal"
        for audited, returned in (("outcome", "outcome"), ("confidence", "confidence"), ("final_mode", "retrieval_mode")):
            assert terminal.payload[audited] == payload[returned]
        assert terminal.payload["attempt_count"] == 0
        allowed = {
            (Path(row["source_file"]).name, row["source_page_or_row"], row["employee_id"], row["attendance_date"])
            for row in rows if row["tenant_id"] == tenant
            and (not filters or filters.get("entity_id", row["entity_id"]) == row["entity_id"])
            and (not filters or filters.get("date", row["attendance_date"]) == row["attendance_date"])
        }
        for citation in payload["citations"]:
            assert (citation["source_file"], citation["source_page_or_row"], citation["employee_id"], citation["attendance_date"]) in allowed
        report[label] = {
            "request_id": request_id, "mode": payload["retrieval_mode"], "outcome": payload["outcome"],
            "confidence": payload["confidence"], "citations": len(payload["citations"]),
            "fallback": terminal.payload["fallback"],
        }
        return payload

    def presence(tenant, day, entity=None):
        return sorted({
            row["employee_id"] for row in rows if row["tenant_id"] == tenant
            and row["attendance_date"] == day and row["status"] == "present"
            and (entity is None or row["entity_id"] == entity)
        })

    def check_presence(payload, expected, mode):
        assert payload["outcome"] == "answered" and payload["retrieval_mode"] == mode
        assert payload["present_employee_ids"] == expected and 0 < payload["confidence"] <= 1
        assert {citation["employee_id"] for citation in payload["citations"]} == set(expected)

    check_presence(ask("present", PRESENT), presence("tenant_a", DAY), "structured")
    check_presence(ask("entity_filter", PRESENT, filters={"entity_id": "ENT-ENG", "date": DAY}),
                   presence("tenant_a", DAY, "ENT-ENG"), "structured")
    check_presence(ask("tenant_b_present", PRESENT, "tenant_b"), presence("tenant_b", DAY), "structured")
    check_presence(ask("hybrid", PRESENT + " Show source evidence."), presence("tenant_a", DAY), "hybrid")
    partial = ask("hybrid_partial", PRESENT + " Show evidence for E999.")
    check_presence(partial, presence("tenant_a", DAY), "structured")
    assert "supporting source evidence could not be added" in partial["answer"].lower()

    for tenant in scopes:
        rates = defaultdict(list)
        for row in rows:
            if row["tenant_id"] == tenant and WINDOW[0] <= row["attendance_date"] <= WINDOW[1] and row["status"] in EXPECTED:
                rates[row["department"]].append(row["status"] in ATTENDED)
        average = ask(f"{tenant}_average", "What was the average attendance for 9-13 March 2026?", tenant)
        assert (average["attended"], average["expected_days"]) == (
            sum(sum(days) for days in rates.values()), sum(len(days) for days in rates.values()),
        )
        assert {citation["attendance_date"] for citation in average["citations"]} >= set(WINDOW)
        assert average["retrieval_mode"] == "structured" and average["outcome"] == "answered"
        if tenant == "tenant_a":
            for kind, choose in (("highest", max), ("lowest", min)):
                result = ask(kind, f"Which department had the {kind} attendance for 9-13 March 2026?")
                proportions = {department: Fraction(sum(days), len(days)) for department, days in rates.items()}
                selected = sorted(department for department, ratio in proportions.items() if ratio == choose(proportions.values()))
                assert result["departments"] == selected and result["outcome"] == "answered"
                assert (result["attended"], result["expected_days"]) == (
                    sum(sum(rates[department]) for department in selected), sum(len(rates[department]) for department in selected),
                )

    evidence = ask("source", "Show evidence for Arun Mehta on 12 March 2026.")
    assert evidence["retrieval_mode"] == "document" and evidence["outcome"] == "answered" and evidence["confidence"] == 1
    assert evidence["citations"] == [{
        "employee_id": "E002", "attendance_date": DAY, "source_file": "tenant_a_engineering_week.csv", "source_page_or_row": "row 9",
    }]
    for label, question in (
        ("unknown_date", "Who was present on 1 January 2026?"),
        ("unknown_employee", "Show evidence for E999 on 12 March 2026."),
        ("outside_evidence", "Show evidence for E101 on 12 March 2026."),
        ("unsupported_text_scope", "Who was present on 12 March 2026 in Finance?"),
    ):
        unavailable = ask(label, question)
        assert unavailable["outcome"] == "unavailable" and unavailable["confidence"] == 0
        assert unavailable["citations"] == unavailable["present_employee_ids"] == []
    for field, value, detail in (
        ("product_id", "other", "product_mismatch"), ("tenant_id", "tenant_b", "tenant_mismatch"),
        ("module", "payroll", "module_not_allowed"), ("role", "viewer", "role_mismatch"),
        ("entity_id", "ENT-SALES", "entity_not_allowed"), ("classification", "restricted", "classification_mismatch"),
    ):
        ask(f"denied_{field}", PRESENT, edits={field: value}, denied=(403, detail))
    ask("denied_filter", PRESENT, filters={"entity_id": "ENT-SALES"}, denied=(403, "entity_not_allowed"))
    ask("invalid_date", PRESENT, filters={"date": "2026-02-30"}, denied=(400, "invalid_date"))
    ask("missing_key", PRESENT, credential="", denied=(401, "missing_key"))
    ask("bad_key", PRESENT, credential="unregistered", denied=(401, "unknown_key"))

    original = next(row for row in rows if row["employee_id"] == "E002" and row["attendance_date"] == DAY)
    engineering = ROOT / manifest["files"][0]["path"]
    lines = engineering.read_bytes().splitlines(keepends=True)
    evidence_line = lines[int(original["source_page_or_row"].split()[-1]) - 1]
    scope = scopes["tenant_a"]
    headers = {"X-API-Key": keys["tenant_a"]}
    duplicated = api.post(
        "/ingest", data=scope, headers=headers, files={"file": ("duplicate.csv", lines[0] + evidence_line)},
    )
    assert duplicated.status_code == 200 and duplicated.json()["status"] == "completed"
    rows.append({**original, "source_file": "duplicate.csv", "source_page_or_row": "row 2"})
    check_presence(ask("duplicate_evidence", PRESENT), presence("tenant_a", DAY), "structured")
    conflict_line = evidence_line.replace(b",Present,", b",Absent,", 1)
    assert conflict_line != evidence_line
    conflicting = api.post(
        "/ingest", data=scope, headers=headers, files={"file": ("duplicate.csv", lines[0] + conflict_line)},
    )
    assert conflicting.status_code == 200 and conflicting.json()["status"] == "completed"
    conflict = ask("conflicting_evidence", PRESENT)
    assert conflict["outcome"] == "unavailable" and conflict["confidence"] == 0 and not conflict["citations"]
    assert "review" in conflict["answer"].lower()
    return report


def main():
    manifest = json.loads((ROOT / "sample_data/expected/canonical_records.json").read_text(encoding="utf-8"))
    keys = {tenant: secrets.token_hex(24) for tenant in ("tenant_a", "tenant_b")}
    with tempfile.TemporaryDirectory(prefix="attendance-query-rehearsal-") as temporary:
        directory = Path(temporary)
        database = f"sqlite:///{(directory / 'assessment.sqlite').as_posix()}"
        with running_api(directory, database, keys) as (api, health):
            assert health["service"] == "up" and health["model_provider"] == "not_configured"
            store = MetadataStore(database, initialize=False)
            try:
                print(json.dumps(run_checks(api, QueryAuditStore(store.engine), manifest, keys), indent=2))
            finally:
                store.engine.dispose()


if __name__ == "__main__":
    main()
