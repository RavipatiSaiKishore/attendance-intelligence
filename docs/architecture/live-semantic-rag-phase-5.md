# Phase 5 - Audit, cache, resilience and operational documentation

## Scope and assessment alignment

Phase 5 of [the implementation plan](live-semantic-rag-implementation-plan.md) extends the local hosted RAG path. The supplied assessment was re-read for its requirements on schema and citation validation, scope enforcement before generation, provider fallback, cache and health support, auditability, and governed feedback. Existing authorization, feedback attestation, citation and structured calculation contracts are retained. The approved synthetic corpus and local Qdrant collection are reused; hosted Docker operation remains deferred.

## Request audit and diagnostics

`app/retrieval/telemetry.py` creates a request-local trace before interpretation, using a context variable reset at request completion. The trace records bounded counters, known outcome codes, elapsed stage durations and validated nonnegative numeric usage values. It does not derive request activity from the shared health counters, which can change concurrently. Generation usage and elapsed duration are returned in the coordinator's per-attempt metadata; a timed-out worker cannot modify an already recorded terminal event.

The scoped durable terminal event now includes the original route, normalized operation, final mode, rewrite result and version, actual embedding identity/provider/model/dimension/collection, projection and query version, configured generation targets, dispatched generation attempts and their outcomes, validation, rendering, fallback, confidence, packed/public source references and selected count. `initial_retrieval` captures the counters and times through the initial retrieval. `operational` includes the complete bounded retrieval, refresh and generation work (including cache hits on refresh); its counts are cumulative across retries, so they are not unique corpus counts. `stage_ms.total` includes rewrite. `attempt_count` still counts only actual generation attempts. `embedding_attempts` includes local embedding work; `embedding_http_attempts` counts hosted HTTP requests. An absent counter represents zero observed activity. Token usage is included only when available/valid; generation attempt token fields can be null. Scope, source IDs, and attestation metadata continue to be stored in the restricted audit store. Raw prompts, raw provider output, credentials, and vectors are excluded.

The structured operation is derived from the existing routing vocabulary. Document clock and field questions use recognized field names. For compound document questions the operation is `attendance_fields`. The existing feedback reference signature and source identity validation are unchanged; the additional audit fields are additive and older audit rows remain readable. Health reports configuration and collection readiness independently from remote calls.

## Cache and dependency resilience

- Cache namespace v4 incorporates collection, embedding identity, projection/query version, corpus revision and separately verified hosted readiness manifest. The manifest includes point write revisions; a repair invalidates an earlier ranking even if SQL did not change. Legacy vector writes/deletions change the local index instance revision; schema compatibility is checked before a vector cache hit. Keyword cache remains independently scoped. Scope, employee, date and revision remain bound to the hashed cache key. Values contain only chunk IDs and every hit is rehydrated through filtered SQL. Invalid or oversized Redis entries are misses; Redis errors are reported in request-local telemetry and search continues. No provider failure or empty vector result is cached as a successful search.
- OpenRouter requests are bounded by a two-slot per-process gate and share a cooldown on HTTP 429; transient 5xx/timeouts retain the existing one bounded retry. Authentication, credit, model and schema failures remain sanitized. Groq rewrite/intent now streams the bounded response envelope and validates a complete assistant message, using the same gate as generation. Raw errors and reasoning are excluded. Missing or incompatible Qdrant collections and incomplete hosted point manifests fail before an embedding request. Exact evidence remains available where current scoped fact coverage is verified; failure of degraded evidence coverage produces search-unavailable rather than a misleading no-record response. Hybrid structured results survive a failed document leg. SQL/audit failures preserve the existing controlled 503 and fail-closed response policy.

## Request budget and configuration

Phase 4 live audit timings for check-in, remote-work and hybrid generation were approximately 3.0-3.4 seconds; the structured calculation was 14 ms. The local UI HTTP timeout is 120 seconds with a 5-second connect timeout. The default `QUERY_BUDGET_SECONDS=90` (configurable 30-100) leaves a 15-second reserve for mandatory SQL revalidation, feedback, and durable audit at the default setting. Optional remote work has a shared cutoff of 75 seconds, including rewrite, vector retrieval, cache, embedding, generation and any refresh. Groq hints are capped at 8 seconds (intent endpoint at 10), hosted embedding at the existing configured 15 seconds, Qdrant reads at 5 seconds, Redis at 2 seconds and generation at 15 seconds per attempt / 20 seconds maximum. The provider deadlines are clamped to remaining budget, and Qdrant/Redis calls are skipped when there is insufficient time for the configured socket timeout. Generation worker and provider concurrency gates prevent unbounded abandoned attempts. SQL uses existing statement/lock timeouts and mandatory verification is allowed to finish, so the request budget is cooperative rather than a hard cancellation of an in-flight database transaction. Uvicorn's current Docker command has no separate request deadline. Docker timing and PostgreSQL integration will need live validation when the user authorizes container cutover.

## Local operation and rollback

Use the existing private `.env` with the approved synthetic data only. Required key names are `OPENROUTER_API_KEY` (Qwen3-Embedding-8B, usage-billed OpenRouter route) and `GROQ_API_KEY` (Qwen 3.8 27B, existing free-tier key subject to quota). Phase 0 recorded the billing distinction and verified the Groq quota; consult the linked provider pages for current prices and limits. No balance top-up or hosted Docker operation is authorized. Document embedding projection contains normalized approved attendance fields; query projection contains allowlisted semantic concepts; grounded claims receive subject aliases, dates and requested facts. Original names and IDs, source locations, question text, raw documents and access decisions stay local.

| Setting | Local value |
|---|---|
| `RETRIEVAL_EMBEDDING_PROVIDER` | `openrouter` |
| `RETRIEVAL_EMBEDDING_MODEL` | `qwen/qwen3-embedding-8b` |
| `RETRIEVAL_EMBEDDING_DIMENSION` | `4096` |
| `QDRANT_PATH` | `./build/local_qdrant` |
| `GENERATION_PROVIDER` | `groq` |
| `GENERATION_MODEL` | `qwen/qwen3.8-27b` |
| `GENERATION_PROMPT_VERSION` | `attendance-v2` |
| `GENERATION_SECONDARY_PROVIDER` | `disabled` |
| `QUERY_BUDGET_SECONDS` | `90` (default) |

Use the [Phase 2 verification and rollback procedure](live-semantic-rag-phase-2.md) for dry run, verify-only, repair and cutover. Generation can be disabled independently by setting `GENERATION_PROVIDER=disabled` and restarting the local API. To operate entirely locally without hosted providers, stop the API, switch to token_hash with an empty model and dimension 32, repair and verify the legacy collection, then restart using the same SQLite corpus. Existing cached semantic IDs cannot cross model namespaces. The local demo API is port 8001 and Streamlit port 8502. The embedded Qdrant directory has one process owner; stop the API for offline index maintenance. Read `/health` for provider configuration, schema/readiness and the last observed call status. Inspect the authorized terminal audit by request ID for actual dispatches, validation, fallback and cache behavior. The health values alone do not establish that a request invoked a model.

## Verification

The first focused regression passed 196 tests covering audit, search cache, vector index, rewrite, embedding, coordinator, query routes and feedback. Three additional focused regressions passed for request-bound audit activity, exact and structured fallback when the optional deadline is exhausted, and OpenRouter 429 cooldown. The first full regression passed 440 tests and identified two failures: the existing OCR ONNX memory-allocation failure and an intent gateway test that mocked the previous nonstreaming transport. The OCR test passed in isolation (33.73 seconds), and the gateway test was updated to use an HTTP mock transport with realistic completion metadata and token usage. The final regular suite ran separately from the memory-intensive OCR case. It passed **446 tests** in 133.71 seconds with one deselected OCR test. The isolated OCR test passed, giving **447 passing tests across the two runs**. The existing Starlette TestClient deprecation warning remained. The final suite includes the new trace isolation, cache repair, invalid Redis entry, generated feedback reference, budget fallback and quota tests.

## Live local audit verification

The authenticated local API loaded the saved OpenRouter/Groq configuration and persistent Qdrant index. Health returned semantic index `ready`, 4,096 dimensions, Groq Qwen 3.8 27B, and the 90-second query budget. These normal API calls used the existing synthetic corpus.

| Query | Initial vector cache / embedding HTTP calls | Groq generation | Outcome and elapsed request time | Request ID |
|---|---|---|---|---|
| Remote-working evidence, 9 March 2026 | miss / 1 (28 input tokens) | 1 accepted, 299 prompt + 56 completion tokens | E002, CSV row 3, 3.547 s | `f38282fa-7b6e-4f72-9565-f1ba7f66133d` |
| Equivalent telecommuting query | hit / 0 | 1 accepted, 299 prompt + 56 completion tokens | same fact and citation, 0.719 s | `47d5e5ef-7795-4933-a173-e5fd7cdca1aa` |
| Average attendance, 9-13 March 2026 | no vector work / 0 | 0 attempts | 80.0% (24/30), 0.031 s | `fc7ea71d-64fa-4b0b-89ef-c2f75b2c931c` |

The two evidence questions each reported six initial distinct candidates and one selected candidate. The refresh reused the same cache and verified source; total cache hits were one and two respectively. Both live Groq results had `rendering=generated`, `validation_reason=accepted`, and no fallback. The structured result had `generation_ineligible` and zero provider attempts. Actual usage and provider identities are persisted under those request IDs. Only one query embedding (28 input tokens) and two Groq generation calls were made in this live check. No document re-embedding or migration was performed.

**Phase 5 status:** complete for the local demonstration. Durable audit and diagnostics, model-aware cache behavior, controlled dependency fallback, bounded optional work and feedback reference semantics have passed the local checks. Docker/PostgreSQL deployment verification and broader end-to-end acceptance remain deferred to the later phases as agreed.
