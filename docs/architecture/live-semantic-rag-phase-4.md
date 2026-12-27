# Phase 4 - Live Groq grounded generation

## Assessment alignment and scope

Implemented Phase 4 of [the RAG plan](live-semantic-rag-implementation-plan.md) for the local synthetic attendance demo. The supplied assessment was re-read for its non-negotiable access filters, approved-evidence grounding, actual citations, PII masking, output-schema validation, controlled fallback and audit requirements. The existing local semantic collection (Qwen3-Embedding-8B, 4,096 dimensions) and Qdrant persistence were reused. No re-embedding or Docker deployment was required.

## Implementation

- `GroqProvider` uses the fixed HTTPS chat-completions endpoint, `qwen/qwen3.8-27b`, strict JSON Schema, non-reasoning mode, a 1,024-token completion limit, bounded input and response envelopes, and explicit timeout. The shared process-local two-slot gate and quota cooldown cover intent classification, rewrite and grounded generation. Rate limits, transport errors, invalid requests, incomplete responses, refusals and malformed output map to sanitized provider outcomes. The selected stack has no secondary provider and issues no duplicate retry.
- The versioned attendance-v2 prompt receives the approved task and typed evidence only. Employee IDs and names are replaced by per-request aliases scoped to entity and subject. Citation identifiers are request-local. The prompt excludes original question text, source files, raw chunks, credentials, scope and unrelated facts. Only approved synthetic data is authorized for hosted processing.
- The claims-v3 validator binds returned facts to the exact issued projection, canonical evidence, citation IDs and required subject/date/field coverage. It rejects extra fields, fabricated values, citations, incomplete coverage and mismatched aliases. Rendering uses locally trusted names, facts and citations, with the existing structured calculation preserved in hybrid results. Source authorization and corpus revision are checked before dispatch and again before final rendering. Provider failure or rejected claims falls back to the refreshed deterministic result where authorized evidence remains available.
- The local private `.env` selects Groq, attendance-v2, 15-second provider timeout, 20-second generation deadline and disabled secondary provider. Existing keys were preserved. The OpenRouter semantic index remains selected. The environment example retains opt-in defaults and documents hosted configuration.

## Live authenticated API results

The live local FastAPI app used the existing synthetic SQLite corpus, persistent Qdrant semantic collection and actual hosted providers. Three eligible questions returned `rendering=generated`, `attempt_count=1`, `validation_reason=accepted`, primary Groq `qwen/qwen3.8-27b` status `ready`, and no fallback. The public facts and citations were resolved locally.

| Question | Verified result | Request ID |
|---|---|---|
| Show check-in evidence for Arun Mehta on 12 March 2026 | E002, 09:08, engineering CSV row 9; generated | `e93d473e-6b0a-4913-be03-69b3e46da4c1` |
| Show evidence of employees working remotely on 9 March 2026 | Arun Mehta (E002), work from home, engineering CSV row 3; generated, limited confidence preserved | `b0bc825c-c91a-49d9-9d00-b9ab073ff2ce` |
| Who was present on 12 March 2026? Show source evidence | Five present employees E002, E003, E005, E006, E007, structured roster and five source rows; generated, limited confidence preserved | `2ef9c68a-e0b4-44ef-948f-263565d0f1bf` |
| What was the average attendance for 9-13 March 2026? | 80.0%, 24 of 30 expected days; structured, zero generation attempts | `e8441b1c-72c4-4b63-8a3a-ed7beb1cc410` |
| Show evidence for Arun Mehta on 12 March 2025 | Unavailable, zero generation attempts | `b6fd3b4f-140f-4052-8057-9a585558fa66` |
| Tenant B asks for Arun Mehta check-in evidence | Unavailable, zero citations, zero generation attempts | `75659079-db55-42a6-9af2-e3211af8e147` |

The live outputs validate the provider's strict schema and model identifier support. The model produces typed grounded claims. The application formats the verified claims into readable text. The first calculation probe returned unavailable when the shell mangled the en dash. A correctly encoded en dash and an ASCII hyphen both returned the canonical calculation. A broader UI walkthrough and operational evaluation are deferred to the later phases of the plan.

## Automated verification

The initial full offline regression run passed 429 tests and one OCR test failed with an ONNX Runtime `bad allocation` error. This is outside the Phase 4 generation path. Final targeted checks include the OCR retry, strict hosted transport envelopes and status codes, shared cooldown, local alias re-binding, invented alias fallback, structured-only skip, tenant filtering, and existing audit/citation and evidence-change tests.
The OCR test passed on retry. The local cutover also revealed that `.env` prompt and timeout settings could affect offline test fixtures, so the test configuration now explicitly selects legacy test defaults before application import. A fresh sequential run of the complete suite after the final transport and source-validation changes passed **438 tests** in 154.21 seconds. The only warning was the existing Starlette TestClient deprecation.

## Final saved-configuration smoke test

After the full regression passed, the local API was instantiated using the saved private `.env` without process-level generation overrides. Health reported Groq, `qwen/qwen3.8-27b`, `attendance-v2`, OpenRouter, and semantic index readiness `ready`. The final hybrid question again returned the five present employees and their citations with one successful Groq attempt, accepted validation and no fallback (`808aa736-6cd9-4b08-9025-fd8bd4b41d25`). The correctly encoded en-dash structured calculation returned 80.0% with zero generation attempts (`479d34a0-6946-4205-8a28-6b709e248015`). Across the live verification, four grounded-generation calls succeeded.

**Phase 4 status:** complete. The live document and hybrid gate, controlled fallback tests, structured-only calculation, tenant isolation and complete offline suite passed. The local API is configured for the next development phase. Docker remains deferred.
