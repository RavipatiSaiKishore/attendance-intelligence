# Assessment sign-off phase 3

This verification covers [export parity and the feedback lifecycle](assessment-signoff-plan.md#phase-3--export-parity-and-feedback-lifecycle) against the assessment's export consistency, scope isolation, and supervised improvement requirements.

## Reproduce

From the project root with the Python 3.12 development environment installed, run:

```powershell
& .\.venv\Scripts\python.exe -m scripts.verify_assessment_export_feedback
```

The walkthrough starts a local Uvicorn API with disposable SQLite metadata and local search stores. It uses synthetic Tenant A and Tenant B records and runs with the optional generation provider disabled. It restarts the API against the same metadata database and test signing key during the feedback checks. Each run emits fresh request IDs.

All **355 tests** passed in the clean Python 3.12 environment without Docker, including the OpenAPI comparison. The suite reported one Starlette TestClient deprecation warning.

## Export evidence

Each group uses one fixed dataset and scope. The verifier reads actual HTTP exports, compares JSON rows with the Excel cells and the canonical JSON attached to the PDF, and checks the PDF's visible record boundaries and source references. It also verifies MIME types, attachment filenames, row counts, masking, and scope metadata.

| Scope | Rows in each format | PDF pages | JSON, XLSX, PDF request IDs |
| --- | ---: | ---: | --- |
| Tenant A Engineering and Finance | 20 | 10 | `adf50517-f255-4c76-94a8-292d5a578567`, `b0fa591b-20a7-49f4-a59c-c1a88ffe1442`, `c11bfc96-605f-4be6-a445-90b4dcacf75e` |
| Finance, 12 March 2026 | 2 | 2 | `4fb1c67b-701d-4215-97b0-42bda2190b2f`, `c2528300-b496-4393-8ff6-fca740707f06`, `aa2dc45a-5672-4f6d-9c86-48f25dcf266a` |
| Date with no records | 0 | 1 | `2c3cba1a-06ab-41b0-92ce-98609e608bc7`, `e59e35a2-4861-4558-9e7b-1be675e0f35a`, `7e31721b-247d-422e-b490-044365aaffd9` |
| Tenant B Sales and the isolated evidence fixture | 20 | 10 | `5c655ca1-4e59-4f37-aa2b-4767c4c15200`, `d9720337-12c5-4ee8-8d46-ccc2641401f1`, `b22e715b-c04f-439a-a315-5c8e05aba1c7` |

Invalid format returned 422, invalid date returned 400, and an out-of-scope entity or tenant returned 403. Explicit blank filters return errors rather than silently widening scope. Materialization is limited in SQL before the format renderer sees the rows. Excel preserves formula-like text as text. The PDF wraps long values and uses readable escape sequences for characters outside its font encoding. Its `attendance-records.json` attachment preserves the exact Unicode records and source references.

## Feedback evidence

Example `536c3461d15d02b76fd688e69747b3b7c697174b8f2ce782623c45473dd080f6` taught the evidence-first layout for Arun Mehta's check-in on 12 March 2026. The equivalent arrival question showed the table before the original narrative. Its scope, structured facts, citations, and confidence matched the baseline. Tenant B had independent records containing E002 and received its own default answer. A different role and narrower entity grants also received the default.

| Step | Request ID | Result |
| --- | --- | --- |
| Baseline | `1ed74003-2f77-45b0-ae03-2ad376e6ad75` | Verified default answer |
| Activate version 1 | `94cb85a7-26dd-4242-b07e-7a855db6addb` | Identical retry reused the activation event |
| Equivalent query | `d93674ab-a3c9-46a9-b21f-f879db6d3fec` | Terminal audit recorded applied version 1 |
| Tenant B reviewer attempts reuse | `ca88e8c7-e448-452a-95e7-1359d6708f69` | Scoped reference lookup returned 404 |
| Activate version 2 | `66fae179-95f3-4cd1-8039-ba2f3d4f2d42` | Stale competing update returned 409 |
| Query after restarting the API | `9497448e-10a6-4c29-ade1-0e2737732bc8` | Terminal audit recorded applied version 2 |
| Deactivate and repeat query | `4c5b079d-b45a-4b82-86b1-e4d24df64968`, `0513cda6-b788-431c-ab5d-c76c79135d6a` | Default layout restored |
| Roll back and repeat query | `130d1074-1b8d-4fca-a9b1-a076d5c23168`, `f22e0c43-d994-4e9e-b1ad-ff4794f38ecf` | Terminal audit recorded applied version 1 |
| Reclassify the cited row, then retry rollback | `e3da04ce-be0c-4fd9-9f9a-6211c4bb329d`, `abbd33db-e2bd-49c7-a8de-aec84e27894c` | Query unavailable with empty citations. Rollback rejected with 409. |

The [export tests](../../tests/security/test_export.py) also verify long filenames, Unicode fidelity, spreadsheet cell types, and SQL scoping. The [feedback regressions](../../tests/integration/test_feedback_reference.py) cover forged responses, unsupported claims, expired references, concurrent lifecycle operations, and atomic rollback after failed writes. See the [feedback training sign-off](feedback-training-signoff.md) for the detailed test-adapter walkthrough.
