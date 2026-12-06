# Assessment sign-off phase 2

This run verifies the [query, isolation, and fallback phase](assessment-signoff-plan.md#phase-2--query-accuracy-isolation-and-fallback) against the assessment's scoped retrieval, grounded answers, unavailable responses, provider fallback, and audit requirements.

## Reproduce the live query checks

From the project root with the Python 3.12 development environment installed, run:

```powershell
& .\.venv\Scripts\python.exe -m scripts.verify_assessment_queries
```

The walkthrough starts a loopback Uvicorn server with disposable SQLite metadata and in-memory Qdrant and cache. It ingests the five non-OCR sample files across both tenants. That gives the calculation a fixed baseline independent of OCR recognition differences. Actual OCR and its exclusion from accepted evidence were verified in the [Phase 1 ingestion record](assessment-ingestion-signoff.md).

The optional model provider is disabled in the live walkthrough. The automated suite separately uses a deterministic provider adapter and dependency fault injection. No local Ollama run was configured for this verification.

All **350 tests** passed in the clean Python 3.12 environment without Docker, including the checked-in OpenAPI comparison. The suite reported one Starlette TestClient deprecation warning.

## Recorded results

The live driver derives expected employee IDs, attendance totals, department rates, and allowed citation targets from the [canonical answer key](../../sample_data/expected/canonical_records.json). It verifies the public response scope and matches each successful or unavailable result to its committed terminal audit entry. The IDs below belong to the disposable run.

| Scenario | Verified result | Request ID |
| --- | --- | --- |
| Tenant A presence on 12 March 2026 | Structured answer includes E002, E003, E005, and E006. Confidence 1.0. | `3c6cbfe5-cebe-4eb9-b2cd-4c92c8a43bab` |
| Tenant A average, 9–13 March | 23 of 29 eligible days, 79.31%. Both dates are represented in citations. | `d0bf7877-3f3f-438d-9a32-8aa3e9ec74ce` |
| Highest department attendance | Engineering, Finance, and People Ops tie at 80%. | `f4cd72d5-90c5-4009-9a55-bbb675824ef4` |
| Lowest department attendance | Facilities, 3 of 4 eligible days. | `64eff74b-7799-446d-b9ef-ecd49dfc2ce2` |
| Arun Mehta evidence on 12 March | Document answer cites E002 in `tenant_a_engineering_week.csv`, row 9. Confidence 1.0. | `21c20d62-df26-4f30-8a41-ba1df93b3470` |
| Presence with source evidence | Hybrid answer preserves the four structured results and their citations. Confidence 0.65. | `fa887156-1c44-4462-8769-e9ea0710b6af` |
| Hybrid request with an unknown evidence subject | The structured leg answers and states that the supporting source evidence could not be added. | `d9a27b12-6f6a-41b8-b641-ab693919baea` |
| Tenant B presence and average | Presence returns E101 only. Average returns 8 of 10 eligible days with Tenant B citations. | `68f5752e-07df-44fe-93bc-148062c11989`, `ae2d64ae-f04e-432c-8901-78d29f98708b` |
| Unknown date and cross-tenant evidence lookup | Both return unavailable with confidence 0 and empty citations. | `fa73a066-0111-43a1-97dc-d70dc0a348a7`, `e3439eef-4c64-457d-96ac-8ad698b72c16` |
| Cross-tenant scope submitted using Tenant A's key | `403 tenant_mismatch` with no answer, citations, or query decision audit. | `d5d8f793-f540-4044-a000-2dcb276e2d30` |
| Duplicate attendance evidence | A second source citation appears for the same employee and day, and the employee is counted once. | `709d3228-b519-4fb0-ac5f-6e9e17941bdf` |
| Conflicting attendance evidence | Unavailable with confidence 0, no citations, and a review notice. | `191eabd2-280f-41ef-8774-fb9664bf3499` |

The same run verified missing and bad keys, the six independent scope mismatches, denied filter widening, an invalid calendar date, an unknown employee, and authorized entity/date narrowing. The calculator now rejects unsupported free-text restrictions such as “in Finance” and “excluding Finance.” The authorized `filters.entity_id` and `filters.date` fields remain available for supported narrowing.

## Automated failure and security evidence

- [Retrieval acceptance tests](../../tests/integration/test_retrieval_acceptance.py) stop gateway denials before classification or stores, exercise vector and cache degradation, and verify safe handling of uploaded instructions and sensitive fields.
- The [generation boundary tests](../../tests/integration/test_generation_boundary.py) verify accepted typed output, fabricated citation rejection, unsupported claims, tenant-local citation binding, timeouts, and audited fallback. The [provider coordinator tests](../../tests/unit/test_generation_coordinator.py) verify overload and deadline handling.
- [Query audit tests](../../tests/integration/test_query_audit.py) verify that a failed start write blocks provider dispatch, a failed terminal write withholds the answer, metadata outages use fixed retryable responses, and committed audit outcomes survive reopening the database.
- [Structured question tests](../../tests/integration/test_structured_questions.py) independently cover eligibility rules, tie handling, duplicate input evidence, and conflicts that affect or leave a calculation valid.
