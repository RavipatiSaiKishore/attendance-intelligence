"""Run the assessment ingestion walkthrough against a disposable local API."""

import hashlib
import json
import os
import secrets
import socket
import sys
import tempfile
from contextlib import contextmanager
from importlib.metadata import version
from pathlib import Path
from threading import Thread
from time import monotonic, sleep
from uuid import uuid4

import httpx
import uvicorn

from app.domain.models import RequestContext
from app.stores.metadata.store import MetadataStore

ROOT = Path(__file__).resolve().parents[1]


@contextmanager
def running_application(app, *, port: int = 0):
    """Serve an already-configured app over loopback for acceptance checks."""
    with socket.socket() as listener:
        listener.bind(("127.0.0.1", port))
        listener.listen()
        port = listener.getsockname()[1]
        server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning"))
        worker = Thread(target=server.run, kwargs={"sockets": [listener]}, daemon=True)
        worker.start()
        try:
            with httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=120, trust_env=False) as client:
                deadline = monotonic() + 30
                while monotonic() < deadline and worker.is_alive():
                    if server.started:
                        health = client.get("/health", timeout=2)
                        health.raise_for_status()
                        yield client, health.json()
                        return
                    sleep(0.1)
                raise RuntimeError("Disposable Uvicorn API failed to start.")
        finally:
            server.should_exit = True
            worker.join(timeout=10)
            if worker.is_alive():
                raise RuntimeError("Disposable Uvicorn API failed to stop.")


@contextmanager
def running_api(directory: Path, database_url: str, keys: dict[str, str], *, signing_key=None, registry=None):
    settings = {
        "ATTENDANCE_DATABASE_URL": database_url, "REDIS_URL": "", "QDRANT_URL": "", "QDRANT_PATH": "",
        "RETRIEVAL_EMBEDDING_PROVIDER": "token_hash", "RETRIEVAL_EMBEDDING_MODEL": "",
        "RETRIEVAL_EMBEDDING_DIMENSION": "32", "OPENROUTER_API_KEY": "", "GROQ_API_KEY": "",
        "GENERATION_MODEL": "", "GENERATION_PROMPT_VERSION": "attendance-v1",
        "GENERATION_TIMEOUT_SECONDS": "5", "GENERATION_DEADLINE_SECONDS": "8",
        "TENANT_A_API_KEY": keys["tenant_a"], "TENANT_B_API_KEY": keys["tenant_b"],
        "TENANT_A_FEEDBACK_REVIEWER_ID": "assessment-reviewer",
        "FEEDBACK_ATTESTATION_ACTIVE_KEY": "rehearsal",
        "FEEDBACK_ATTESTATION_KEYS": json.dumps({"rehearsal": signing_key or secrets.token_hex(32)}),
        "GENERATION_PROVIDER": "disabled", "GENERATION_SECONDARY_PROVIDER": "disabled",
    }
    previous_env = {name: os.environ.get(name) for name in (*settings, "TENANT_B_FEEDBACK_REVIEWER_ID")}
    previous_dir = Path.cwd()
    try:
        os.environ.update(settings)
        os.environ.pop("TENANT_B_FEEDBACK_REVIEWER_ID", None)
        os.chdir(directory)
        loaded = "app.main" in sys.modules
        from app.main import app as default_app, create_app

        if loaded or registry is not None:
            app = create_app(registry=registry)
            if not loaded:
                default_app.state.store.engine.dispose()
                default_app.state.vector_index.client.close()
        else:
            app = default_app

        try:
            with running_application(app) as connection:
                yield connection
        finally:
            app.state.store.engine.dispose()
            app.state.vector_index.client.close()
    finally:
        os.chdir(previous_dir)
        for name, value in previous_env.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


def run_checks(client, store, keys, manifest):
    def headers(scope):
        return {"X-API-Key": keys[scope["tenant_id"]]}

    def upload(scope, name, content):
        return client.post("/ingest", data=scope, headers=headers(scope), files={"file": (name, content)})

    def job(scope, job_id):
        return client.get(f"/ingest/{job_id}", headers={**scope, **headers(scope)})

    cases = []
    for fixture in manifest["files"]:
        scope = {**fixture["ingest_context"], "role": "hr_admin"}
        path = ROOT / fixture["path"]
        content = path.read_bytes()
        checksum = hashlib.sha256(content).hexdigest()
        assert checksum == fixture["sha256"], f"Sample checksum mismatch for {fixture['path']}"
        response = upload(scope, path.name, content)
        assert response.status_code == 200, f"{path.name}: {response.text}"
        result = response.json()
        assert result["status"] == "completed" and result["record_count"] == fixture["row_count"]
        assert result["checksum"] == checksum and not result["failures"]
        status = job(scope, result["job_id"])
        assert status.status_code == 200, status.text
        stored_job = status.json()
        assert stored_job["status"] == "completed" and stored_job["completion_state"] == "complete"
        assert stored_job["checksum"] == checksum and stored_job["normalized_record_count"] == fixture["row_count"]
        context = RequestContext(**scope)
        rows = [record.model_dump() for record in store.list_records(context) if record.source_file == path.name]
        chunks = [chunk for chunk in store.list_chunks(context) if chunk.source_file == path.name]
        assert len(rows) == len(chunks) == fixture["row_count"]
        expected = [
            {**row, "source_file": path.name} for row in manifest["records"] if row["source_file"] == fixture["path"]
        ]
        if fixture["input_type"] == "scanned_image":
            observed = {row["source_page_or_row"]: row for row in rows}
            assert set(observed) == {row["source_page_or_row"] for row in expected}
            for reference in expected:
                row = observed[reference["source_page_or_row"]]
                for field in ("employee_name", "attendance_date", "source_file", "department", "entity_id", "classification", "tenant_id", "module", "product_id"):
                    assert row[field] == reference[field], (path.name, field)
                for field in ("employee_id", "status", "check_in", "check_out", "total_hours"):
                    value = row[field]
                    assert value is None or value == reference[field] or (field == "employee_id" and value == "unreadable")
                if reference["review_status"] == "needs_review":
                    assert row["review_status"] == "needs_review"
                    assert row["check_out"] is None and row["total_hours"] is None
                if row["review_status"] == "accepted":
                    assert row["extraction_confidence"] >= manifest["confidence_review_threshold"]
                    assert row["employee_id"] == reference["employee_id"] and row["status"] == reference["status"]
            assert set(store.scoped_chunk_ids(context, {scope["entity_id"]}, None)) == {
                chunk.id for chunk in chunks if chunk.review_status == "accepted"
            }
            assert {
                item.record.employee_id
                for item in store.scoped_attendance(context, {scope["entity_id"]}, ("2026-03-12", "2026-03-12"))
            } == {row["employee_id"] for row in rows if row["review_status"] == "accepted"}
        else:
            by_reference = {row["source_page_or_row"]: row for row in rows}
            assert len(by_reference) == len(rows)
            for wanted in expected:
                actual = by_reference.get(wanted["source_page_or_row"], {})
                differing = [name for name in wanted if name not in actual or actual[name] != wanted[name]]
                assert not differing, f"Canonical row mismatch for {fixture['path']} {wanted['source_page_or_row']}: {differing}"
        repeated = upload(scope, path.name, content)
        assert repeated.status_code == 200 and repeated.json()["status"] == "unchanged"
        assert len([chunk for chunk in store.list_chunks(context) if chunk.source_file == path.name]) == len(rows)
        cases.append({
            "file": path.name, "rows": len(rows), "review": sum(row["review_status"] == "needs_review" for row in rows),
            "job_id": result["job_id"], "request_id": result["request_id"],
        })

    first, other = manifest["files"][:2]
    scope = {**first["ingest_context"], "role": "hr_admin"}
    context = RequestContext(**scope)
    path = ROOT / first["path"]
    content = path.read_bytes()
    changed = content.replace(b"Engineering", b"Engineering Updated")
    assert changed != content
    replacement = upload(scope, path.name, changed)
    assert replacement.status_code == 200 and replacement.json()["status"] == "completed"
    old = store.list_chunks(context, active_only=False)
    assert sum(chunk.document_status == "superseded" for chunk in old) == first["row_count"]
    matches = store.matching_chunks(context, {scope["entity_id"]}, "E002")
    assert matches and all("Engineering Updated" in chunk.text for chunk in matches)
    assert job({**other["ingest_context"], "role": "hr_admin"}, cases[0]["job_id"]).status_code == 404
    assert job({**scope, "entity_id": "ENT-FIN"}, cases[0]["job_id"]).status_code == 404
    assert job(scope, str(uuid4())).status_code == 404
    assert upload({**scope, "entity_id": "ENT-SALES"}, path.name, content).status_code == 403
    for name, malformed in (("bad.txt", b"unsupported"), ("bad.xlsx", b"broken workbook"), (path.name, b"bad,header\n")):
        assert upload(scope, name, malformed).status_code == 400
    expected_active = sum(item["row_count"] for item in manifest["files"] if item["ingest_context"]["tenant_id"] == scope["tenant_id"])
    assert store.count_chunks(context) == expected_active
    return cases, replacement.json()["request_id"]


def main() -> None:
    manifest = json.loads((ROOT / "sample_data/expected/canonical_records.json").read_text(encoding="utf-8"))
    keys = {tenant: secrets.token_hex(24) for tenant in ("tenant_a", "tenant_b")}
    with tempfile.TemporaryDirectory(prefix="attendance-ingestion-") as temporary:
        directory = Path(temporary)
        url = f"sqlite:///{(directory / 'assessment.sqlite').as_posix()}"
        with running_api(directory, url, keys) as (api, health):
            assert health["service"] == "up"
            assert health["model_provider"] == "not_configured"
            store = MetadataStore(url, initialize=False)
            try:
                files, replacement_id = run_checks(api, store, keys, manifest)
            finally:
                store.engine.dispose()
            print(json.dumps({
                "python": sys.version.split()[0],
                "packages": {name: version(name) for name in ("fastapi", "uvicorn", "sqlalchemy", "qdrant-client", "rapidocr-onnxruntime", "onnxruntime")},
                "health": health, "samples": files, "replacement_request_id": replacement_id,
            }, indent=2))


if __name__ == "__main__":
    main()
