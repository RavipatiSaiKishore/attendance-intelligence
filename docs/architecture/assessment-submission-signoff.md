# Assessment submission walkthrough

This is the recorded Phase 4 rehearsal for the supplied *AI Assignment Document.docx*. It covers the acceptance scenarios in section 7 and the submission checklist in sections 8 and 10.

## Run from the submitted sources

Use Python 3.12. From the extracted project root in PowerShell:

```powershell
python -m venv .venv
& .\.venv\Scripts\python.exe -m pip install -c docs/tested-dependencies.txt '.[dev]'
& .\.venv\Scripts\python.exe -m pip check

$assessmentOutput = Join-Path ([IO.Path]::GetTempPath()) ('attendance-rehearsal-' + [guid]::NewGuid().ToString('N'))
& .\.venv\Scripts\python.exe -m scripts.verify_assessment_export_feedback --full-rehearsal --evidence-dir $assessmentOutput

$env:ATTENDANCE_DATABASE_URL = 'sqlite:///:memory:'
$env:GENERATION_PROVIDER = 'disabled'
$env:GENERATION_SECONDARY_PROVIDER = 'disabled'
$testTemp = Join-Path ([IO.Path]::GetTempPath()) ('attendance-tests-' + [guid]::NewGuid().ToString('N'))
& .\.venv\Scripts\python.exe -m pytest -q -p no:cacheprovider "--basetemp=$testTemp"
```

The optional constraints document the versions verified on Windows with Python 3.12. The live runner binds to loopback, provisions disposable API keys and a signing key, and starts with an empty SQLite database. It retains the same database through the feedback restart. It writes a transcript and masked synthetic sample exports to the new evidence directory. Keep the output directory outside the source checkout. Each run uses new request IDs.

Run `python -m scripts.build_assessment_archive` to rebuild the ZIP and its SHA-256 sidecar. The builder checks local Markdown targets and packages an explicit set of source and evidence paths. It excludes checkout caches, database files, and local environment files.

## Recorded walkthrough

The [HTTP transcript](../assessment-rehearsal/walkthrough.json) records the rehearsal run from an extracted submission candidate. The [JSON](../assessment-rehearsal/finance-export.json), [Excel](../assessment-rehearsal/finance-export.xlsx), and [PDF](../assessment-rehearsal/finance-export.pdf) attachments are the two-row Finance export from the same run.

1. **Startup and ingestion.** The API returned `service=up`. It accepted 43 rows across the six synthetic files, with completed jobs and matching checksums. The real RapidOCR run processed the reception image. Review and accepted evidence remain separately scoped, as verified in the [ingestion sign-off](assessment-ingestion-signoff.md).
2. **Successful answers.** Engineering presence on 12 March returned E002. The Engineering average for 9–13 March was 8 of 10 days. Arun Mehta’s document answer cited `tenant_a_engineering_week.csv`, row 9. The hybrid answer retained the structured result and its source evidence. The transcript includes confidence and citations for these responses.
3. **Unavailable and denied requests.** An unknown employee produced an unavailable answer with confidence zero and no citations. Tenant A’s key received `403 tenant_mismatch` when it submitted Tenant B’s scope.
4. **Export.** All three formats agreed for 33 Tenant A rows, 20 Tenant B rows including the isolated test fixture, two Finance rows on the requested date, and an empty date. The PDF contains the same canonical values as its JSON attachment. The Finance contact fields are masked.
5. **Feedback.** Version 1 of example `7b7d2bf8b5cda9347d70f73b7678825bbee5bfd9cb2ae212e5428331f2fa8924` added the evidence-first layout to an equivalent question. Tenant B, a different role, and a narrower entity grant retained the default layout. Version 2 survived restart. Deactivation restored the default and rollback restored version 1. Reclassifying the cited record made its evidence unavailable and caused the stale rollback to return `409`.

| Correlation point | Request ID |
| --- | --- |
| Cited document answer | `479e6412-bbb9-48bf-a58e-1dc4b1b62ddb` |
| Unavailable evidence | `4e43a761-7010-47c2-b2dc-8842c2f1d590` |
| Cross-tenant denial | `f634923d-61d3-4f60-8e4b-6dcb03121012` |
| Feedback version 1 applied | `aadc8f0e-07de-4218-9c4b-d8ed5e8d4e8f` |
| Feedback version 2 after restart | `49156193-9a57-4c7b-a466-fb8541f2d615` |
| Rollback to version 1 | `fbaa1dce-c282-4bc2-b958-5043aff49925` |

## Mandatory scenario evidence

| Assessment scenario | Verification |
| --- | --- |
| Mixed-format ingestion, source traceability, OCR uncertainty | [Mixed-format tests](../../tests/integration/test_mixed_format_ingest.py), [row and chunk tests](../../tests/integration/test_chunks.py), and the [actual ingestion run](assessment-ingestion-signoff.md). |
| Idempotency and changed versions | [Checksum, replacement, and concurrency tests](../../tests/integration/test_chunks.py) and [index retry tests](../../tests/integration/test_vector_index.py). |
| Structured totals, comparisons, grounded evidence, unavailable results | [Structured tests](../../tests/integration/test_structured_questions.py), [retrieval acceptance](../../tests/integration/test_retrieval_acceptance.py), and the [live query record](assessment-query-signoff.md). |
| Tenant, role, entity, and classification isolation | [Gateway tests](../../tests/security/test_api_gateway.py), [retrieval denial tests](../../tests/integration/test_retrieval_acceptance.py), and [export tests](../../tests/security/test_export.py). |
| Uploaded instructions, claim validation, and PII | [Generation boundary tests](../../tests/integration/test_generation_boundary.py), [retrieval acceptance](../../tests/integration/test_retrieval_acceptance.py), and [export tests](../../tests/security/test_export.py). |
| Provider failure and mandatory audit | [Coordinator tests](../../tests/unit/test_generation_coordinator.py) and [query audit tests](../../tests/integration/test_query_audit.py) verify fault injection, fallback, and audit commit gates. |
| Feedback improvement, isolation, deactivation, and rollback | [Feedback integration tests](../../tests/integration/test_feedback_reference.py), the [lifecycle sign-off](assessment-export-feedback-signoff.md), and the recorded rehearsal above. |
| Export consistency and provenance | [Export tests](../../tests/security/test_export.py) and the three real files linked above. |

## Verification boundary

The extracted submission candidate passed the rehearsal and all **360 tests** on Python 3.12.16 without Docker. No tests were skipped. The gateway test matched the checked-in OpenAPI to the live schema. `pip check` passed, and the exported canonical schema matched the application model. The test suite reported one Starlette TestClient deprecation warning.

The submission path uses a real loopback Uvicorn API, SQLite, in-memory Qdrant and cache, and RapidOCR. Provider success, failure, and timeouts are exercised with test adapters. Docker was unavailable in the verification environment, so live Compose, PostgreSQL, and Redis checks remain open. A live Ollama demonstration was outside the configured environment. The [architecture diagram](system-architecture.md), [canonical record schema](../schema/attendance-record.json), and [OpenAPI](../openapi/openapi.json) describe the delivered interfaces. A SHA-256 sidecar accompanies the final ZIP.
