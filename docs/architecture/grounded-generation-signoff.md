# Grounded generation verification

This sign-off covers Phase 5 of the [grounded generation plan](grounded-generation-plan.md) and the generation, isolation, and governance requirements in sections 3, 4.2, 5, and 7 of the assessment. The walkthrough uses synthetic attendance data.

## Run the checks

From the project root with the project dependencies installed, run the following in PowerShell.

```powershell
$env:ATTENDANCE_DATABASE_URL = 'sqlite:///:memory:'
$env:GENERATION_PROVIDER = 'disabled'
$env:GENERATION_SECONDARY_PROVIDER = 'disabled'
$generationTestTemp = Join-Path ([IO.Path]::GetTempPath()) ('attendance-generation-' + [guid]::NewGuid().ToString('N'))
python -m pytest -q -p no:cacheprovider "--basetemp=$generationTestTemp"
```

The tests use a deterministic provider adapter and transport doubles. Audit persistence and concurrent query tests use separate temporary file-backed SQLite databases. The gateway tests compare the [checked-in OpenAPI document](../openapi/openapi.json) with the live application schema.

All 287 tests passed without Docker. The suite reported one Starlette TestClient deprecation warning.

| Scenario | Verified result |
| --- | --- |
| Arun Mehta on 12 March 2026 | The provider receives only approved fields. The public citation identifies E002 in `tenant_a_engineering_week.csv`, row 9. The audit records accepted validation and generated rendering. |
| Invalid output or provider failure | Fabricated IDs, false facts attached to valid IDs, malformed JSON, abstention, and timeouts preserve the verified deterministic answer. Attempt and fallback codes are available by request ID. |
| Hybrid, structured, or insufficient evidence | A generated hybrid document answer preserves the calculator result and its citations. Structured-only, partial, unavailable, and over-budget paths skip generation. |
| Scope and untrusted content | A denied scope reaches neither retrieval nor generation. Each concurrent tenant binds citation ID `1` to its own evidence and rejects the other tenant's facts. Uploaded instructions, synthetic email, and submitted instruction text stay out of the tested provider input, response, and logs. |
| Audit and source changes | A changed source invalidates stale output. Audit start failure prevents dispatch, and terminal write failure withholds the answer. Scoped lookup finds committed events after creating a new app instance against the same metadata database. |

## Live local provider walkthrough

The automated sign-off used the test adapter. No local Ollama runtime was configured for this run.

With a configured local-only Ollama instance and a persistent metadata database, use the [provider setup](../../README.md#generation-provider-boundary) and [engineering sample upload](../../README.md#run). Submit `Show evidence for Arun Mehta on 12 March 2026.` with the Tenant A engineering scope. Confirm that the reply cites E002, `tenant_a_engineering_week.csv`, row 9. Use its request ID in the internal audit lookup to confirm a terminal event with `rendering=generated`, `validation_reason=accepted`, and the local provider's model reference. A citation alone can also come from deterministic fallback.
