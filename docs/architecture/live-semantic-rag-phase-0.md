# Live semantic RAG — Phase 0 baseline and configuration

## Scope and assessment alignment

Phase 0 of [the implementation plan](live-semantic-rag-implementation-plan.md) establishes the baseline, provider configuration and outbound data boundary. The assessment document was read from the supplied `AI Assignment Document.docx` on 19 December 2026. Sections 3.1–3.2 require the gateway and retrieval layer to enforce product, tenant, entity, module, RBAC and classification before model context is assembled. Sections 4.1–4.4 require synthetic data, idempotent ingestion, structured calculations, cited evidence, feedback and restricted export. Sections 5–7 require grounding, PII controls, audit, controlled provider fallback, health diagnostics and tests. Section 10 permits configurable and simulated providers for the MVP.

The target stack remains Qwen3-Embedding-8B on OpenRouter, Qwen 3.8 27B on Groq, Qdrant cosine retrieval and the existing canonical SQL store. Phase 0 validates the target settings and retains the running local provider configuration. Activating a hosted adapter that has not yet been implemented fails explicitly at startup or backfill. The transport work begins in Phases 1 and 4. No hosted document embedding creation, reindexing or environment switch was performed in Phase 0.

## Baseline — commit `81a96f8`

The existing Docker project `attendance-demo` had API, UI, PostgreSQL, Redis and Qdrant running; the latter three reported healthy. The workspace `.env` has both provider key entries populated, while the private `.env.docker-demo` file has a Groq key entry and no OpenRouter key entry. The running API confirmed Groq credentials were present. No key value was printed. The Docker model setting was generation disabled with token-hash embeddings. Existing unrelated Office temporary files and the implementation plan were preserved.

| Scope | Active documents (all version 1) | Attendance records | Accepted searchable chunks |
|---|---:|---:|---:|
| Tenant A / ENT-ENG | 1 | 10 | 10 |
| Tenant A / ENT-FIN | 1 | 10 | 10 |
| Tenant A / ENT-HR | 1 | 5 | 5 |
| Tenant A / ENT-FAC | 1 | 5 | 5 |
| Tenant A / ENT-REC | 1 | 3 | 1 |
| Tenant B / ENT-SALES | 1 | 10 | 10 |
| Total | 6 | 43 | 41 |

All documents have the attendance module and internal classification. There are 43 chunks in SQL, of which 41 are active and accepted. Qdrant collection `attendance_chunks` contains 41 points, size 32, cosine. Counts are a baseline, not proof of exact ID/payload correspondence; Phase 2 must compare scoped IDs and validate the collection. The observed Qdrant client 1.20.0 emitted a compatibility warning against server 1.12.5. Existing baseline searches succeeded; Phase 2 needs compatible client/server version verification before migration.

### Uncached query traces

The following requests were executed against the persisted Docker SQL and Qdrant stores from a separate API instance inside the container. A process-local cache implementation returned misses and dropped writes, avoiding a shared Redis flush. The existing API audit path recorded request IDs. A separate retrieval call with the same scope and no cache supplied the source types. The existing model provider was disabled, so all generation attempt counts were zero and all renderings deterministic.

| Case | Request ID | Route | Outcome | Citations | Evidence sources | Reason or fallback | Total ms |
|---|---|---|---|---:|---|---|---:|
| Arun check-in, 12 March 2026 | `cfd84539-4b32-4999-afd7-a187245ca544` | document | answered | 1 | keyword, vector | provider_disabled | 532 |
| Arun arrival, 12 March 2026 | `77871b5e-3ac7-44c0-9c64-6f628b91790d` | document | answered | 1 | keyword, vector | provider_disabled | 56 |
| Present, 12 March 2026, with source evidence | `812852b4-598a-41d9-8e04-deeb8a0ddb8c` | hybrid | answered | 5 | structured, vector | provider_disabled | 171 |
| Average, 9–13 March 2026 | `9700613e-bcb3-4df1-b5f5-7da59b69a977` | structured | answered | 30 | structured | provider_disabled | 59 |
| Tenant B asks for Arun evidence | `1d89c67e-4595-4f8e-a88d-817b9d387b69` | document | unavailable | 0 | none | unresolved_employee | 13 |
| Arun evidence, 1 January 2025 | `ba9e02b1-152c-4670-a3b1-871881dc5941` | document | unavailable | 0 | none | unresolved_employee | 13 |
| Remote-working evidence, 9 March 2026 | `133583ae-c7a5-45b4-9fa6-70356e077d8c` | document | unavailable | 0 | none selected | insufficient_relevance | 81 |

An initial date-range probe was corrupted by the PowerShell pipe encoding (the en dash became `?`). A subsequent probe used an escaped Unicode en dash and reproduced the successful structured query. The local chat follow-up sequence “Who had bad attendance?”, “below 90%”, “9–13 March 2026” requested missing constraints and resolved to the below-90-percent threshold with the correct date window. This check used the local resolver with the cloud classifier stubbed to `other`; no model rewrite claim is made.

## Provider configuration and availability

| Setting | Legacy/default | Target hosted setting after transport implementation |
|---|---|---|
| RETRIEVAL_EMBEDDING_PROVIDER | token_hash when no model; ollama for legacy local model-only config | openrouter |
| RETRIEVAL_EMBEDDING_MODEL | empty or local Ollama model | qwen/qwen3-embedding-8b |
| RETRIEVAL_EMBEDDING_DIMENSION | 32 for token hash; existing configured Ollama dimension | 4096 |
| RETRIEVAL_EMBEDDING_TIMEOUT_SECONDS | inherits vector timeout | 15 (initial proposed value) |
| OPENROUTER_API_KEY | secret, optional until selected | required |
| GENERATION_PROVIDER | disabled or ollama | groq |
| GENERATION_MODEL | configured local model or empty | qwen/qwen3.8-27b |
| GENERATION_TIMEOUT_SECONDS / GENERATION_DEADLINE_SECONDS | 5 / 8 | 15 / 20 (initial proposed values) |
| GROQ_API_KEY | existing intent secret | required for groq generation |
| GENERATION_SECONDARY_PROVIDER | disabled or legacy ollama | disabled |

`AuthSettings` validates explicit provider/model/dimension compatibility, required hosted key format, hosted deadline relationships and secondary-provider compatibility. Existing local model-only configurations remain supported. API and backfill share the embedding selector and timeout settings; the example environment contains commented hosted settings. The API receives the configured Compose environment file, and the UI environment contains only the API URL. The existing UI HTTP timeout is 120 seconds with a 5-second connection timeout. The proposed model timeouts fit within that client budget individually. Measure total request latency in later phases before adopting them in production.

Health exposes selected configuration, credential presence, collection schema status and last embedding call status separately from existing model diagnostics. An existing compatible collection yields `embedding_index_readiness=not_verified` pending Phase 2's corpus completeness checks. Health checks contact local dependencies only and do not invoke hosted inference.

- OpenRouter currently lists `qwen/qwen3-embedding-8b` at $0.01 per million input tokens for DeepInfra, Nebius and Prime Intellect, with SiliconFlow listed at $0.04 per million. Confirm the chosen upstream and cost at local embedding time. For 41 chunks, the existing 2,000-character chunk limit gives at most 82,000 raw characters before the approved projection; actual token usage must be measured from the projection. No balance or live embedding request was checked in this phase.
- The authenticated Groq model catalog request returned HTTP 200 and included `qwen/qwen3.8-27b`. The official model card lists JSON Schema Mode and instruct mode. The public free-plan table lists 10 requests/minute, 100/day, 8,000 tokens/minute and 200,000/day for the model. A single local synthetic schema probe using the workspace Groq key returned HTTP 200, the exact target model and the expected strict JSON object. It used 31 prompt and 7 completion tokens, with response headers reporting limit/remaining requests 100/99 and limit/remaining tokens 8,000/7,937 at the time of the call. This confirms the advertised request/day and token/minute limits for that key. No attendance data was included. The probe is separate from the disabled-generation baseline queries; it does not verify grounded generation.
- User clarification for subsequent phases: use OpenRouter only when creating embeddings locally first, then revisit Docker usage. Hosted Docker calls and any top-up are deferred until the user revisits the decision. The selected account balance and local embedding run remain Phase 1 verification dependencies.

References: [OpenRouter model and pricing](https://openrouter.ai/qwen/qwen3-embedding-8b), [Groq model](https://console.groq.com/docs/model/qwen/qwen3.8-27b), [Groq rate limits](https://console.groq.com/docs/rate-limits).

## Approved outbound-data boundary

On 19 December 2026 the user approved minimized, normalized **synthetic assessment data only**, with names and IDs kept local wherever possible. The assessment expressly prohibits real personal attendance records. The hosted setup is for the synthetic demo corpus; classification alone does not establish that an uploaded file is synthetic. Keep other datasets on the local path unless the application receives a separate authorized data-policy design.

| Stage | Allowed outbound input | Stays in the service |
|---|---|---|
| OpenRouter document embedding | Stable versioned canonical text from accepted status, permitted normalized department/category labels, evidence-relevant date and validated check-in/check-out/total-hours where useful. Dates can remain local filters where they provide no semantic benefit. | Raw chunk, OCR/prose, source names/paths/page/row, employee names and IDs, sensitive email, notes, credentials, raw status, tenant/product/entity/module/RBAC/classification and internal record IDs |
| OpenRouter query embedding | Bounded task instruction and semantic terms from the validated question, including canonical status and supported field intent; allowed department/category labels where relevant | Original question, names and IDs resolved locally, exact dates, entity/tenant filters, raw instructions, credentials and access context |
| Groq intent/rewrite | Existing vocabulary projection and locally bound placeholders; bounded allowed operation/status/field or rewrite hints | Original identifiers, access scope, date/employee resolution and permission decisions |
| Groq grounded generation | Request-bound opaque citation IDs, requested approved normalized fact fields, date and per-request subject aliases when needed | Server-owned citation metadata, source paths, actual internal record IDs, access context, secrets, raw chunks and unrelated facts |

`app/ingestion/chunks.py:evidence_text` includes date, employee ID/name, department, status and source references. Its redaction is appropriate for the current local search path but the raw resulting string is broader than the approved hosted embedding projection. Phase 1 must build the outbound text from allowed typed fields, not send `chunk.text` unchanged. Use the current approved-label and approved-clock validators, finite hours checks and canonical status values; sanitize labels further for outbound use or omit invalid/unnecessary ones. Empty projections, nonaccepted rows, malformed fields and unauthorized scope must not dispatch external calls. Date/employee/status constraints must continue to apply locally before search and across SQL hydration. Document and query embedding projections must be versioned consistently.

`app/generation/service.py:prepare_provider_request` currently verifies request ownership, active versioned evidence, entity scope, citations, fields and coverage. Its provider projection includes employee ID and the date; the task can also contain raw employee IDs. Phase 4 must use request-local subject aliases where possible, including the task, claims and evidence, and locally validate/rebind those aliases before rendering. A specifically requested approved synthetic employee display label may be provided only if required for the answer; otherwise render it from local validated evidence. Preserve exact per-record claim comparison, subject coverage, conflict checks and corpus revalidation. Do not pass raw source strings, arbitrary document instructions, or store handles into either provider.

The later adapters must use fixed HTTPS endpoints, TLS verification, no redirects, bounded input/output, sanitized errors, bounded retry/deadline and explicit provider identity. Review the upstream provider's data-processing and retention settings before the first local embedding run. No synthetic attendance record was sent to OpenRouter during this phase. No real attendance data is authorized for this demonstration.

## Verification and handoff

- Pre-change full suite: 372 passed. Warnings were existing Starlette TestClient deprecation and an inaccessible pytest cache directory. The focused post-change provider/security suite: 56 passed. The full post-change suite passed 389 tests before the final additional health diagnostic test was added. The final focused provider, generation-boundary and security suite (including that new test) passed 59 tests. The TestClient deprecation warning remained.
- All three existing assessment verifiers completed successfully with exit code 0 in disposable local APIs: `scripts.verify_assessment_ingestion`, `scripts.verify_assessment_queries`, and `scripts.verify_assessment_export_feedback`. An initial parallel run hit a Windows paging-file allocation failure while loading OpenCV; running the verification scripts sequentially resolved it without changing the application or system configuration.
- Phase 0 configuration tests cover legacy mapping, explicit selection, dimension mismatch, missing/malformed key, hosted timeout/deadline, secondary configuration, local origin validation, safe staged activation, collection schema status and last embedding call.
- The remote-working retrieval gap and disabled generation are reproduced and intentionally remain scheduled for Phases 3 and 4. The current Docker deployment remains on its original configuration and image. No Qdrant collections were created or deleted in the live deployment and no attendance rows were reimported. The test suite uses disposable indexes and data.
- Phase 1 should install and test the OpenRouter transport, confirm the minimal outbound projection, and perform the approved local embedding run, with observed token usage and model identity. Phase 2 should resolve the observed Qdrant compatibility warning and verify exact scoped corpus completeness before any Docker cutover. Docker hosted inference requires the user's subsequent decision.

**Phase 0 status:** configuration, baseline, assessment alignment, local Groq capability probe and user-approved synthetic outbound boundary complete. Local OpenRouter embedding creation is the next phase's live dependency. The selected hosted providers remain inactive in the running Docker application.
