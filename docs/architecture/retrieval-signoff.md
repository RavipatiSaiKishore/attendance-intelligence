# Retrieval verification and sign-off

Phase 5 of the [retrieval and context building plan](retrieval-context-plan.md) verifies the retrieval stage against sections 3.1–3.2, 4.2, 5, and 7 of the supplied assessment brief.

## Run the verification

Run these PowerShell commands from the project root with the project dependencies installed. The suite uses SQLite and local Qdrant, with a test client behind the Redis adapter. A fresh pytest temporary directory keeps the run independent of previous test data.

```powershell
$env:ATTENDANCE_DATABASE_URL = 'sqlite:///:memory:'
$attendanceRetrievalTestTemp = Join-Path ([IO.Path]::GetTempPath()) ('attendance-retrieval-' + [guid]::NewGuid().ToString('N'))
python -m pytest -q -p no:cacheprovider "--basetemp=$attendanceRetrievalTestTemp"
```

For the shorter retrieval walkthrough and isolated unit checks, add `tests/unit/test_retrieval_quality.py tests/integration/test_retrieval_acceptance.py` to the pytest command. The complete run also compares [the checked-in OpenAPI schema](../openapi/openapi.json) with `create_app().openapi()`.

The full suite passed all 191 tests and reported one Starlette TestClient deprecation warning.

## Expected walkthrough

The walkthrough uploads the synthetic Engineering and Sales CSVs through `POST /ingest` and requests evidence through `POST /query`.

| Scenario | Verified result |
|---|---|
| Tenant A asks for Arun Mehta's evidence on 12 March 2026 | `200 answered` in document mode with confidence `1.0`. The citation identifies E002, `tenant_a_engineering_week.csv`, row 9, and `2026-03-12`. |
| Tenant A asks who was present on 12 March and requests the source | `200 answered` in hybrid mode. In this walkthrough only Engineering is loaded for Tenant A, so the result contains E002 and Engineering evidence. |
| Tenant A asks who was present on 1 January 2026 and requests the source | `200 unavailable` with confidence `0` and empty citations. |
| Tenant A's key submits Tenant B's scope | `403 tenant_mismatch` with a request ID. The response contains neither source references nor record counts. A valid Tenant B request for 12 March returns only E101. |
| The vector query times out and Tenant A requests E002 on 11 March | Scoped exact evidence still answers in document mode with confidence `0.65` and an explanation of the fallback. A vector-only source request returns `200 unavailable`. |
| SQLite holds an exclusive lock | `503 query_audit_unavailable` with a request ID because the lock also blocks the required audit write. The request terminates under the configured lock wait and an identical query succeeds after the lock is released. |

The full synthetic week also verifies Tenant A's average of 23 attended days out of 29 expected days, or 79.31%. Engineering, Finance, and People Ops tie for highest attendance. Facilities has the lowest attendance at 75%, or 3 of 4 expected days.

## Security and failure checks

- Gateway tests cover missing and unknown keys, mismatches in each authorized scope field, an unauthorized entity filter, and an invalid date filter. Store and classification spies verify that denied requests stop at the boundary. RBAC is validated at the gateway. Product, tenant, module, entity, classification, and applicable date and canonical candidate predicates are enforced before vector selection.
- A fabricated point with matching scope cannot consume a top-K slot in dated or undated vector search. Canonical ID batches preserve the global top-K. A linked row reclassified during packing is rejected on revalidation, and a hybrid answer rechecks its structured result after the document leg. Active source replacement and stale cache hydration are also covered.
- Uploaded instruction text is treated as data. Tests check the public response, generator-facing JSON, Redis keys and values, and operational logs for raw keys, a synthetic finance email, injected text, and cross-tenant employee evidence.
- Failure tests exercise Redis timeouts and malformed entries, uncached vector failures, both directions of hybrid fallback, a metadata outage, and a corpus that changes across bounded retry attempts.
- The handoff test consumes only the returned JSON and request-local citation allowlist. A fabricated citation ID is rejected. Budget tests verify UTF-8 bytes, overlapping employee and status coverage, compact-source fallback, and preservation of full deterministic totals when the generation pack is incomplete.

## Retrieval limitations

- Source questions use deterministic rewriting, supported explicit dates, scoped exact identities, and a lexical coverage threshold. Ambiguous identities require clarification. Partial periods, such as a month without a day or range, and negated attendance predicates require a supported restatement. Exact names handle Unicode casing on SQLite while preserving distinctions such as a sharp S versus a double S.
- The pack holds at most eight entries and 8 KiB, including citation metadata. Larger structured results retain their deterministic citations. A pack missing its required evidence is ineligible for generation.
- Persistent dated vector searches require current payloads and scoped candidate readiness. Existing points can be upgraded with `python -m scripts.backfill_retrieval_index`. Verification uses local Qdrant, Redis client doubles, and SQLite. Remote dependency latency and persistent index rollout were outside this run.
- This verifies the retrieval handoff. The assessment's provider-generated answer validation, durable audit trail, and feedback loop need their own sign-off.
