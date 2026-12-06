# Assessment sign-off phase 1

This run verifies the clean setup and ingestion phase of the [assessment sign-off plan](assessment-signoff-plan.md#phase-1--clean-setup-and-ingestion) against the assessment's canonical schema, extraction traceability, OCR review, idempotency, and scope requirements.

## Reproduce

From a clean checkout with Python 3.12, follow the [README setup instructions](../../README.md#run). For the disposable walkthrough, run the setup through dependency installation and then run this command from the project root.

```powershell
& .\.venv\Scripts\python.exe -m scripts.verify_assessment_ingestion
```

The script opens a loopback Uvicorn server with a temporary SQLite database. It uses Qdrant and search cache in memory, disables the optional generation provider, and generates separate synthetic Tenant A and Tenant B credentials. The Tenant A credential has the explicit reviewer grant. The script verifies the sample checksums, normalized rows, scoped job responses, repeat uploads, and replacement behavior. It prints IDs for correlation during the run and shuts down the API before removing its temporary database.

## Recorded clean run

- Python **3.12.16** in a fresh environment installed with `pip install '.[dev]'`. The dependency check passed. The supported version range now reflects the OCR package. The initial Python 3.14 clean install could not resolve the declared OCR dependency.
- FastAPI **0.165.1**, Uvicorn **0.55.0**, SQLAlchemy **2.1.9**, Qdrant client **1.20.0**, RapidOCR **1.4.4**, and ONNX Runtime **1.32.0**.
- Health returned `service=up` and `model_provider=not_configured`. The other health fields are placeholders. The upload, job, and source checks exercised the actual local SQLite and Qdrant paths.
- Docker CLI was unavailable in this environment. The Compose database setting was corrected to the variable read by the app. Live Compose, PostgreSQL, and Redis verification remain open.
- The full clean Python 3.12 suite passed all **347 tests** without Docker, including the live-schema comparison against the checked-in OpenAPI. The suite reported one Starlette TestClient deprecation warning.

| Sample | Rows | Needs review | Upload job ID |
| --- | ---: | ---: | --- |
| Tenant A engineering CSV | 10 | 0 | `cd3f2ae5-165b-49c7-a0ca-92d75714581b` |
| Tenant B sales CSV | 10 | 0 | `59a85879-7ea6-4bc9-83ce-4f936a5f639e` |
| Tenant A finance XLSX | 10 | 0 | `73cb95e5-127e-4419-8b53-062be1a38e14` |
| Tenant A People Ops DOCX | 5 | 0 | `847a93b7-ac77-4e35-b5f6-4eced4473cd9` |
| Tenant A facilities text PDF | 5 | 0 | See the walkthrough command output |
| Tenant A scanned reception register | 3 | 2 | `543462b1-277d-468b-8ca3-8ca1441f202f` |

The 40 non-OCR records matched the [canonical answer key](../../sample_data/expected/canonical_records.json) after normalizing source labels to the basenames used by HTTP upload. The scan produced one accepted row and two review rows using actual OCR. The walkthrough compared confirmed values to the reference and verified that review rows stayed out of scoped search and structured attendance results.

An unchanged repeat left one active set of rows and chunks per file. The changed engineering upload superseded the old version, and the active lookup returned updated evidence. Its request ID was `af28e3a9-9d68-4d1d-9f6b-27b9b0a18d69`.

## Failure checks

- Malformed and unsupported files returned `400`. A denied upload returned `403`. Unknown, cross-entity, and cross-tenant job lookups returned `404`.
- Job status now applies entity, classification, and role filters in addition to product, tenant, and module. Its response includes the stored checksum.
- Automated checks exercise locked metadata storage, failed chunk writes, concurrent replacement, and malformed containers. The vector regressions retry through `POST /ingest` after a failed index write or a vector reset. They verify that persisted records and chunks are reused, recoverable points are restored, and reclassified evidence is excluded. These failures were injected separately from the live successful ingestion run.
- OCR field boundaries keep a neighboring status or hours token out of the name or check-out field. The tests accept engine-dependent review results only when recognized values agree with the reference and uncertain records stay out of accepted results.
