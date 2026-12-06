# Feedback and training verification

Phase 5 of the [feedback training plan](feedback-training-plan.md) verifies sections 4.3, 5, and 7 of the assessment. The tests use synthetic attendance data and a temporary metadata database.

## Reproduce the checks

From the project root with dependencies installed, run the full suite in PowerShell.

```powershell
$env:ATTENDANCE_DATABASE_URL = 'sqlite:///:memory:'
$env:GENERATION_PROVIDER = 'disabled'
$env:GENERATION_SECONDARY_PROVIDER = 'disabled'
$feedbackTestTemp = Join-Path ([IO.Path]::GetTempPath()) ('attendance-feedback-' + [guid]::NewGuid().ToString('N'))
python -m pytest -q -p no:cacheprovider "--basetemp=$feedbackTestTemp"
```

To print a fresh set of walkthrough request IDs, append `-s tests/integration/test_feedback_reference.py -k test_feedback_walkthrough` to the pytest command and use a fresh temporary directory. The walkthrough uses the normal HTTP routes with the provider disabled. Separate tests use an injected deterministic provider to verify the generation boundary. The gateway tests compare the [checked-in OpenAPI](../openapi/openapi.json) with the live schema.

All 327 tests passed without Docker. The suite reported one Starlette TestClient deprecation warning.

## Recorded walkthrough

The run used example ID `c892a8b18366b20cbef43d0fc0b866e4ca0f92507d0a16320a16af315f8cf4d5`. The original request asked for Arun Mehta’s check-in evidence on 12 March 2026. The equivalent request asked for arrival evidence for E002 on the same date. It added a table with check-in **09:08** before the existing narrative and preserved the citation to `tenant_a_engineering_week.csv`, row 9. The audit matched the activated example and version.

| Step | Gateway request ID | Observed result |
| --- | --- | --- |
| Baseline query | `929a4358-9df5-46b1-930b-04efc7f3e5a2` | Default narrative and trusted citation. |
| Activate version 1 | `95b6f71d-3187-4f23-9442-899a8e95c0b4` | Approved and active. |
| Equivalent query | `d420670f-d4f9-49ec-b57d-a97eb09a07e3` | Evidence-first answer, with version 1 recorded in the query audit. |
| Concurrent Tenant B query | `4e49b0c4-de16-4767-85f7-f49e404cb160` | Default answer citing its own uploaded file. |
| Tenant B attempts reuse of the original reference | `c22c7d77-5d42-4e45-8122-8f38c23dc9a1` | `404 feedback_reference_not_found`. |
| Activate version 2 | `a88063cd-6a40-4fe0-a97c-cd10038f386c` | Version 2 replaces version 1. |
| Equivalent query after reopening the database | `24566589-6415-4011-809c-79f6d705b4eb` | Version 2 still applies. |
| Deactivate version 2 | `6b900039-d137-4a01-9202-23f312034f2b` | Active pointer cleared. |
| Equivalent query after deactivation | `588c2618-01c7-4f94-a545-6b4f902089ac` | Default presentation restored. |
| Roll back to version 1 | `cebc5478-b448-40b4-b564-fc3b7dcd83e6` | Governance transaction restores version 1. |
| Equivalent query after rollback | `829e6ed6-6788-48c4-b21e-a26a7dcd36ce` | Evidence-first answer and an applied version 1 audit record. |

The recorded IDs belong to that temporary test run. Rerunning the walkthrough creates new IDs.

## Edge cases verified

- The feedback and rollback endpoints reject independent product, tenant, module, role, classification, anchor entity, and effective-grant changes. Query and audit reads use the same scope boundary.
- Canonical attestations bind the original response to its request ID and scope. Tampered responses, invalid citation indexes, omitted claims, altered totals, unsupported fields, and retired verification keys fail validation.
- Instruction-like text in an upload and a feedback rationale, plus synthetic email, stay out of provider input, public responses, and captured logs. Evidence-table rendering escapes untrusted source syntax. Structured results preserve their attested totals.
- Concurrent activation and rollback each commit one winning operation. Idempotent retries reuse the original event, and failed governance or activation writes leave the previous state intact.
- Changed or reclassified evidence blocks reuse. Optional feedback-store failure gives the verified default, and mandatory query audit failure withholds the answer. Retention reporting protects active examples and referenced attestations.
