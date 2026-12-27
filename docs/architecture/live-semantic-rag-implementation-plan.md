# Live semantic RAG implementation plan

## 1. Objective and scope

Deliver a working attendance RAG pipeline in the existing Docker application using hosted learned embeddings and live grounded answer generation. The demonstration must show successful semantic retrieval, citations tied to authorized source records, correct attendance calculations, predictable fallback behavior, and meaningful audit evidence of actual model execution.

This plan follows the review of the running chatbot and a source-code inspection of the current repository. The previously reported 173 passing dedicated tests establish a historical baseline. They must be rerun against the implementation. No live API calls, data migrations, or feature changes are performed by this planning document.

### Approved target stack

| Component | Configuration |
|---|---|
| Intent classification and query rewriting | Groq `qwen/qwen3.8-27b` |
| Document and query embeddings | OpenRouter `qwen/qwen3-embedding-8b` |
| Vector dimensions | 4096 |
| Vector distance | Cosine |
| Vector store | Existing Qdrant service |
| Metadata and attendance calculations | Existing SQL metadata store and structured query engine |
| Retrieval | Authorized keyword, semantic and structured retrieval, with deterministic fusion and relevance checks |
| Grounded generation | Groq `qwen/qwen3.8-27b` |
| Context packing, citations, validation and feedback | Existing application contracts, strengthened where needed |
| Deployment | Existing Docker Compose services; hosted models require no local model download or GPU |

The embedding model is a Qwen model hosted through OpenRouter's OpenAI-compatible embeddings API. The provider is OpenRouter, and the model identifier is exactly `qwen/qwen3-embedding-8b`. Use independent `GROQ_API_KEY` and `OPENROUTER_API_KEY` secrets. Groq supplies the chat API and OpenRouter supplies embeddings. Qdrant compares document vectors with query vectors from the same embedding model and configuration. Groq receives the retrieved, approved text or fact projection.

OpenRouter advertises a per-token charge for this embedding model. The user previously requested a free-only solution, and subsequently selected OpenRouter explicitly. Treat live paid calls as a deployment dependency requiring a funded key and an explicit spending decision before use. The plan itself can be implemented and tested with mocked providers at zero API cost. Check the actual price and available balance before the live indexing run, estimate tokens from the corpus, and set a suitable key/account spending limit if supported. Keep automatic top-ups off for a demonstration with a fixed budget. If the selected account has no credits, preserve a working deterministic configuration and report the live embedding run as blocked. Any provider substitution requires its own model identity, quality evaluation and index migration.

## 2. Gaps and repository findings

| Finding | Evidence or implementation location | Required outcome |
|---|---|---|
| Token-hash embeddings | `app/stores/vector/embedding.py` defines `LocalEmbedder` with 32 dimensions; `build_vector_index` uses Ollama only when an embedding model is configured | API-generated semantic vectors for both indexing and queries |
| Generation disabled | `app/auth/keys.py`, `.env.example`, `app/main.py`; review observed zero attempts and `provider_disabled` | Groq attempts and successful validated generation on eligible live requests |
| Semantic paraphrase failure | Review question about employees working remotely on 9 March 2026 returned `insufficient_relevance` | Correct scoped evidence for remote-working synonyms |
| Literal relevance gate | `app/retrieval/quality.py` normalizes limited status wording and rejects candidates by remaining term overlap even if vector retrieval succeeds | Shared canonical concepts and evidence-aware relevance checks |
| Limited model-assisted rewriting | `app/orchestration/chat_intent.py` invokes Groq on a privacy-projected question for selected chat fallbacks and returns an operation label | Bounded semantic rewrite intent for document and hybrid queries, with validated original constraints |
| Existing vector migration marker | `DocumentIndexRevision` and `mark_indexed` track payload version per document; `_existing_ids` also checks payload version | Readiness tracked for the selected embedding/index version, including existing records and partial reindexing |
| Existing generation safety boundary | `app/generation/service.py`, `prompt.py`, `validation.py`, `coordinator.py` and `rendering.py` use approved evidence and validated claims | Preserve existing safety checks while using a live Groq adapter and sufficient status/field coverage |
| Provider metadata | `app/main.py` `_provider_target` currently labels built providers as Ollama/local model | Correct sanitized provider/model identities and reliable audit telemetry |
| Cache and live proof | `app/stores/cache/search_cache.py` uses scoped chunk IDs and embedding identity | Prevent reuse across model/projection changes and prove direct provider calls on cache misses |

Keep ingestion, normalization, OCR, accepted-record handling, structured calculations, tenant isolation, feedback, and document-version semantics operational. Existing documents should be re-embedded from accepted searchable chunks. Reimporting original files risks duplicate facts and unnecessary extraction work.

## 3. Intended request flow

```mermaid
flowchart TD
    A[Authenticated question] --> B[Resolve authorized scope and original constraints]
    B --> C[Local normalization and optional Groq intent or rewrite]
    C --> D{Validated route}
    D -->|Structured or hybrid| E[SQL attendance calculations]
    D -->|Document or hybrid| F[Exact keyword and scoped semantic search]
    F --> G[OpenRouter query embedding]
    G --> H[Qdrant cosine retrieval]
    H --> I[SQL hydration and eligibility verification]
    F --> I
    I --> J[Fusion, factual relevance and conflict checks]
    J --> K[Bounded evidence pack and citation coverage]
    K --> L{Eligible grounded generation?}
    L -->|Yes| M[Groq approved task and evidence]
    M --> N[Validate claims, citations and current corpus]
    L -->|No| O[Verified deterministic answer or controlled unavailable]
    N -->|Valid| P[Render grounded response with server-owned citations]
    N -->|Failure| O
    E --> P
    E --> O
    P --> Q[Audit and feedback reference]
    O --> Q
```

Ingestion flow: extract and normalize, commit accepted metadata and chunks, project searchable text, embed documents, write versioned Qdrant points, verify completeness, mark the applicable index ready. A failure after metadata commit leaves a recoverable indexing job. Search revalidates canonical records against the current authorized scope.

## 4. Phase 0 — Baseline, configuration and data boundary

### 4.1 Capture the baseline

- Run `git status --short`, locate repository instructions, record current commit, Docker service status, existing test results and configuration names without printing keys. Preserve existing unrelated working-tree files.
- Run the existing test suite and the assessment verification scripts where their prerequisites are available. Record failures and distinguish pre-existing failures from regressions.
- Inventory active accepted chunks, document versions, scope combinations, record counts, and existing Qdrant collection names and vector schema. Record counts or sanitized identifiers in the migration report.
- Capture uncached traces for the seven review questions and existing supported chat follow-ups. Record route, retrieval sources, selection reason, evidence count, generation attempts, rendering mode and latency.
- Verify the exact configured Groq model, response-format capabilities and free-tier quota. Recheck OpenRouter embedding availability and price against official model documentation. Provider catalog presence alone is insufficient to establish live API access.

### 4.2 Introduce explicit settings

Proposed demo configuration (secret values supplied locally through the existing environment mechanism):

```dotenv
RETRIEVAL_EMBEDDING_PROVIDER=openrouter
RETRIEVAL_EMBEDDING_MODEL=qwen/qwen3-embedding-8b
RETRIEVAL_EMBEDDING_DIMENSION=4096
RETRIEVAL_EMBEDDING_TIMEOUT_SECONDS=15
OPENROUTER_API_KEY=
GROQ_API_KEY=
GENERATION_PROVIDER=groq
GENERATION_MODEL=qwen/qwen3.8-27b
GENERATION_TIMEOUT_SECONDS=15
GENERATION_DEADLINE_SECONDS=20
GENERATION_SECONDARY_PROVIDER=disabled
```

The names for new settings and timeout values are proposed starting points. Validate them against the existing coordinator, UI request timeout, provider rate limits, and measured latency before finalizing. Keep `.env.example` placeholders and explanatory comments. API secrets belong in the existing untracked environment file or deployment secret store, never in source, UI configuration, audit events, or generated artifacts.

- In `AuthSettings`, add an explicit embedding-provider selector such as `token_hash`, `ollama`, and `openrouter`. Preserve backward compatibility for existing local Ollama model configurations through an explicit legacy mapping and tests. An ambiguous provider/model combination must produce a clear configuration error.
- Extend the generation provider selector to `groq`. Reuse `groq_api_key` as `SecretStr`; add an OpenRouter secret with safe errors. Keep legacy disabled/Ollama and injected test paths supported.
- Validate dimensions, model identifier, timeout and deadline relationships, empty credentials, and unsupported secondary combinations at startup. Keep hosted mode opt-in. Separate configured, credentials-present, index-ready, and last-call-success diagnostics. Liveness should remain meaningful without generating a paid request on each health check.
- Update `app/main.py`, `scripts/backfill_retrieval_index.py` and every factory caller to use one consistent provider configuration. Verify `docker-compose.yml` passes the existing env file to the API container; keep secrets out of the UI container.

### 4.3 Authorize model inputs and minimize them

The current architecture intentionally limits cloud intent to projected task vocabulary and existing generation to an approved fact projection. Hosted embeddings add another outbound data boundary. Define and document the allowed fields for the assessment's synthetic records before enabling hosted operation. For real employee data, confirm organizational permission and provider processing/retention terms before making outbound calls.

- Embed a stable, safe projection of an accepted chunk from normalized fields, including attendance status and permitted evidence-relevant text. Inspect current chunk text construction before deciding whether any raw text is appropriate. Exclude credentials, unnecessary identifiers, unapproved personal details, arbitrary document instructions, physical file paths and raw OCR blobs. Ensure the representation preserves semantic distinctions needed for retrieval. Use local exact employee resolution and scope filters for identity-specific matching wherever possible.
- For query embedding, locally resolve scope, dates, names and identifiers first. Send the minimized semantic query and task instruction, with sensitive identifiers replaced or omitted where feasible. Keep canonical original constraints locally. Apply the same privacy policy to the rewrite provider and the existing generation projection.
- Review `app/retrieval/packing.py` approved labels and clocks, and `prepare_provider_request` in `app/generation/service.py`. Preserve the principles of request-bound evidence and deterministic validation. The hosted adapter must not inherit the ability to retrieve more records or access tools.
- Use fixed approved HTTPS provider endpoints, certificate verification, no redirects, bounded requests/responses, timeouts and sanitized error mapping. Avoid leaking bearer tokens through exception strings, debug logs, Docker inspection output or audits.

**Gate:** baseline captured, configuration contract agreed, synthetic-data outbound projection approved, hosted cost decision resolved for live execution.

Phase 0 implementation evidence and the approved local-first boundary are recorded in [the Phase 0 baseline and configuration report](live-semantic-rag-phase-0.md). Hosted Docker use remains a later user decision.

## 5. Phase 1 — OpenRouter learned embeddings

### 5.1 Provider adapter

Extend `app/stores/vector/embedding.py` with an `OpenRouterEmbedder` while retaining the `Embedder` interface for existing callers. Introduce separate document and query operations (or an equivalent explicit input role), with a compatibility adapter for local providers. Update `VectorIndex._write_missing` to use the document operation and `search_similar` to use the query operation.

- POST to `https://openrouter.ai/api/v1/embeddings` with bearer authentication, `model=qwen/qwen3-embedding-8b`, float encoding and text input. Verify actual endpoint support for specifying `dimensions=4096`; use the full model output and verify exactly 4096 values even if the parameter is omitted. Pin an appropriate upstream provider if necessary to maintain consistent embeddings; confirm selection and terms before sending records.
- Qwen recommends a retrieval instruction for query inputs. Use a versioned instruction such as `Given an attendance evidence query, retrieve relevant accepted attendance records and source evidence for the requested status, time, employee or date.` Apply it consistently to query inputs. Document embeddings use the defined document projection.
- Validate input lengths against the actual hosted model/provider limit and the application's own query/chunk limits. Handle empty/whitespace input locally. Oversized input must be rejected or chunked according to a documented deterministic policy. Avoid silent truncation of required evidence.
- Validate the HTTP response, JSON shape, model identity when returned, one vector for every input, index mapping for batches, exact dimension, finite numeric values (excluding booleans), nonzero norms, and bounded body size. Reject extra/missing/duplicate response indices, malformed JSON, NaN/Inf, wrong dimensions and empty vectors.
- Support bounded batch document requests if the chosen upstream supports them. Use configurable batch size and token/body limits; verify stable input-to-output mapping before Qdrant writes. For the small corpus, sequential single-item or small batches are acceptable when simpler and within quota.
- Classify failures as missing configuration, invalid authentication, payment/quota, rate limit, timeout, upstream unavailable, invalid model or invalid response. Retry only transient failures with bounded jitter/backoff and a shared operation deadline, honoring reasonable `Retry-After` values. Avoid retry storms or repeated financial errors. Adapt the current `IndexFailure` mapping so callers see safe, actionable reasons.
- Generate an immutable embedding identity from provider, actual embedding model, dimension, distance, upstream pin where applicable, document projection version and query instruction version. Store a stable fingerprint/cache version and model-specific collection name. Never include a secret in the fingerprint. Distinguish a query-only version change from a document-space change so migration decisions remain explicit.

### 5.2 Index integration

- In `app/stores/vector/index.py`, construct the selected embedder via the shared factory, preserving memory-backed Qdrant for tests and existing local modes.
- Create a dedicated semantic collection using `VectorParams(size=4096, distance=Distance.COSINE)`. Never issue learned queries against the 32-dimensional `attendance_chunks` collection. Validate distance and dimensions on creation and reuse; handle concurrent collection creation by re-reading and validating the resulting collection.
- Write the embedding identity, projection version and relevant payload version alongside the current product/tenant/entity/module/classification/document/employee/date payload. Reuse stable chunk IDs. Validate existing point identity and payload scope before skipping work, and keep the SQL hydration check authoritative.
- Retain numeric date and employee scoping, active document filtering, expected chunk ID filtering, candidate limits, and post-search SQL authorization. If the collection is absent or incomplete, return a controlled degraded result. Do not silently substitute token-hash vectors into the semantic collection or query path.
- Add a bounded diagnostic mode that reports collection identity, expected vs indexed counts, search score/rank statistics, and provider calls without logging vectors or raw data.

**Gate:** adapter contract tests pass, actual hosted smoke test returns a valid 4096-dimensional vector when credentials and budget are available, and an in-memory/persistent Qdrant integration test confirms cosine search using the correct collection.

See [Phase 1 implementation and local verification](live-semantic-rag-phase-1.md) for the adapter, privacy projection, and live persistent-vector smoke results. Local corpus reindexing and cutover are Phase 2 work.

## 6. Phase 2 — Reindex existing documents and safely cut over

### 6.1 Migration design

Reuse `scripts/backfill_retrieval_index.py` and `VectorIndex.backfill_scope`. Extend them to report counts and use model-specific readiness. The current document marker records only payload version and cannot prove a different embedding collection is complete. Introduce an index identity-aware marker or equivalent verified manifest with document ID/version, applicable collection identity, projection/payload version, expected chunk count and completion status. Support old metadata databases through a tested additive schema migration or conservative readiness derivation. Avoid relying on a legacy marker to skip semantic indexing.

- Provide a dry-run inventory for every active authorized demo scope, including tenant A and tenant B and every permitted entity/classification used by the data. Cross-check scope enumeration against canonical records, since the existing script enumerates demo registry keys. Avoid accepting externally supplied privileged scopes.
- Record the legacy collection and settings, corpus revision and document counts before mutation. Take an appropriate database backup and Qdrant snapshot/export if supported by the deployment, and verify storage availability. Keep the legacy collection available for rollback.
- Build the 4096-dimensional collection side by side. Use stable point IDs and idempotent upserts. Resume after partial failures by checking each target point and its identity, rather than assuming a document already indexed in the legacy collection is complete. Report attempted, succeeded, skipped and failed chunks by scope, with sanitized dependency reasons.
- Ingestion writes metadata before vector writes. Ensure new/superseded documents and retry endpoints use the same target configuration. On failure, leave metadata committed and the affected target index incomplete. Only mark completion after verified writes and current-document revalidation. Ensure retrying a partially indexed document cannot insert duplicate attendance records.
- Coordinate backfill with ingestion. For the demonstration, pause write activity during migration or take a bounded maintenance window, verify revisions before and after, then catch up changed documents. Under concurrency, revalidate document activity and version around writes; remove or ignore orphaned/superseded points and recheck readiness. Keep filtered searches safe even if old points remain temporarily.
- Extend readiness checks to undated and dated semantic searches. Existing dated search verifies expected scoped counts; undated search must distinguish genuinely empty scopes from missing/partial indexing. A cached successful result must never bypass current authorization or mask incomplete reindexing. Maintain a clear reason for index not ready.
- Verify exact expected scoped IDs against indexed points, schema and payload fields. Confirm no unexpected active visibility, compare document/record counts before and after, and test representative positive and negative queries. Index completeness must be 100% for the active accepted demo chunks before declaring semantic retrieval ready.

### 6.2 Cutover and rollback

1. Build and validate the new collection with a migration configuration that does not expose incomplete results to users.
2. Enable the selected provider/collection in the API environment and recreate the API container. Validate health/readiness, cache namespace, scoped search and new ingestion.
3. Keep existing SQL metadata, documents, feedback and audits. Invalidate vector cache by versioned namespace, including projection/instruction version and corpus/index revision. A backfill completion or repair must invalidate incomplete positive vector results if the index previously allowed them.
4. If cutover fails, switch configuration back to the prior known working provider/collection and generation setting. Confirm the legacy index is complete for any records written after the initial migration. Repair it from active chunks where required. Restore from backup only when actual corruption warrants it and after a verified recovery decision.
5. Keep the old collection until validation and rollback window are complete. Any eventual deletion of Qdrant data is a separate explicit destructive operation.

Suggested operational commands (finalize exact options with the implementation):

```powershell
docker compose up -d --build api ui
docker compose exec -T api python -m scripts.backfill_retrieval_index
docker compose ps
```

Use the migration configuration and readiness procedure above before exposing the new collection. Do not remove named volumes or run a destructive Compose reset. Verify the actual working directory and module entry point in the API image.

**Gate:** all active scoped target chunks indexed with correct identity, legacy data available, SQL counts unchanged, restart and retry verified, no cross-tenant vectors returned.

The user approved local-first cutover and the 241 accepted local synthetic chunks. See [Phase 2 local migration and cutover](live-semantic-rag-phase-2.md) for the completed migration, backup, local readiness checks and rollback procedure. Docker cutover is deferred.

## 7. Phase 3 — Semantic query understanding and hybrid relevance

The failed remote-work question is a concrete regression target. A better embedding model alone may retrieve the relevant row and still fail at `assess_document`, because `question_requirements` treats unknown paraphrase tokens as mandatory literal matches. Fix the query semantics and evidence checks together.

### 7.1 Shared normalized concepts

- Establish one canonical status vocabulary aligned with `AttendanceStatus` and existing labels. Recognize WFH, working from home, remote work, working remotely, telecommuting, and close grammatical variants as `work_from_home`. Normalize check-in/arrival and check-out/departure and supported total-hours wording. Keep employee and department names intact during normalization.
- Apply the same concepts to `app/orchestration/intent.py`, `app/retrieval/rewrite.py`, `app/retrieval/quality.py`, `app/orchestration/route.py`, and chat follow-up interpretation where needed. Reuse a single normalization representation across route selection, embedding query, status/field coverage and deterministic rendering.
- Preserve negation, comparison operators, bounds, plural scope and conjunction/disjunction semantics. Examples such as “not working remotely,” “present or remote,” “remote and absent,” “remote work policy,” and “worked from home except Arun” require explicit semantics. Route unsupported combinations to focused clarification or controlled unavailable. Avoid broadening them to all remote workers.

### 7.2 Model-assisted query rewriting

Extend Groq assistance beyond the current `IntentDecision(operation, reason)` for eligible ambiguous or free-form document/hybrid retrieval. Inspect both `/chat` and direct `/query` and place shared rewrite logic where both normal entry points benefit. Maintain the existing chat clarification and `ThresholdContext` behavior.

- Parse and validate original request constraints locally first, including employee names/IDs, explicit date or date range, entity restrictions, requested fields, calculation/comparison and unsupported clauses. Only authenticated request context grants access.
- Use deterministic normalization as the low-latency path for common supported synonyms. Invoke Groq when it adds meaningful interpretation for otherwise unresolved supported language. Send the privacy-projected question or locally substituted placeholders with a versioned structured task.
- Define a strict, small, versioned JSON schema for allowed route/operation hints, canonical status/field hints, bounded semantic query expansion, and clarification/unsupported indicator. Groq output must never carry authoritative tenant IDs, entity permissions, calculation input values, employee identity, or date-window overrides. Reject malformed or unknown output, excess fields, contradictory concepts and unexpected data placeholders. Keep original constraints and re-run route/date/subject validators after applying hints.
- Preserve the distinction between asking for source evidence and requesting a structured list/count/calculation. A rewrite of “show evidence of employees working remotely on 9 March 2026” must retain the evidence requirement and date. Handle ambiguous subjects, invalid years, conflicting explicit dates and unresolved employees without falling back to unrestricted retrieval.
- Reuse the existing Groq endpoint and authentication patterns from `chat_intent.py`. Bound rewriting latency and concurrency; share rate-limit awareness with grounded generation because they use the same key/model. Ensure transient, malformed, disabled and quota responses degrade to verified local interpretation or clarification. Avoid adding repeated model calls for the same question when chat resolution invokes retrieval.

### 7.3 Retrieval fusion and relevance

- Continue exact lookup for names/IDs and structured predicates for scope, dates and canonical status. Search the learned vector collection for semantic relevance. Use deterministic stable fusion/reranking (existing ranking where adequate, or rank-based fusion with documented tie-breaks). Keep exact subject/mandatory-field matches dominant.
- Preserve vector similarity scores or explicit rank metadata internally if required for calibrated decisions. The existing search returns SQL-hydrated chunks ordered by rank, and the `Candidate` contract captures vector rank only. Add score metadata where needed through an internal result type while preserving existing callers and cache behavior. Calibrate scores from labeled positive/negative attendance questions; cosine is a ranking signal, not a probability.
- Separate mandatory evidence predicates (authorized subject/scope, dates, canonical status, requested fields) from optional semantic wording. A validated canonical status or field can satisfy its synonym tokens. For residual unsupported requests, require meaningful evidence and sufficient relevance; top-k presence alone must not make arbitrary evidence eligible. Do not globally remove the lexical relevance gate or confidence safeguards.
- For all-employee/date status list requests with evidence, use authorized canonical records to establish expected coverage. A top-k cap or packed citation limit must not imply a complete roster. Test and explicitly handle partial lists, multiple employees/days, repeated names across entities, duplicated source versions and missing required fields. Where full scope is too large, use existing deterministic results plus explicit evidence limits or clarify scope. Never silently claim completeness.
- Keep deduplication by source/record, peer conflict checks across canonical rows outside vector candidate limits, evidence packing limits and deterministic ordering. Preserve status matching and citations on both normal and degraded paths. Ensure `question_requirements` and `DocumentCoverage` agree on normalized status and requested fields.
- Preserve structured answers as deterministic SQL-derived facts for averages, rankings, thresholds and counts. For hybrid queries, attach verified supporting evidence while keeping the calculated result exact.

**Gate:** all remote-work paraphrases return the correct authorized source evidence for the date, irrelevant phrases do not return unrelated records, negative/ambiguous requests are safely handled, and legacy exact lookups and structured computations still pass.

See [Phase 3 semantic query understanding and hybrid relevance](live-semantic-rag-phase-3.md) for the implemented bounded rewrite, coverage handling and labeled local provider traces.

## 8. Phase 4 — Live Groq grounded generation

### 8.1 Implement and wire the transport

- Add `GroqProvider` to `app/generation/providers.py`, implementing `GenerationProvider` and `TimedGenerationProvider` from the existing contracts. Use the existing `httpx` dependency and Groq chat completion endpoint `https://api.groq.com/openai/v1/chat/completions`.
- Build messages from `system_template` and `prompt_data`, with a strict response schema where supported by this model/provider. Keep the existing versioned claim contract and use a new prompt version if its semantics are extended. Use a bounded completion-token budget, nonstreaming output, and the supported instruct/non-reasoning mode (`reasoning_effort=none`) to avoid exposing reasoning or wasting free-tier quota. Verify actual response-format support and provider limits with a smoke test.
- Parse bounded envelopes and require a complete assistant content response. Handle empty choices/content, unexpected tool calls, refusal, truncated output, malformed JSON, unsupported format and excessive response size. Treat returned text as untrusted. Never render raw model errors, content or reasoning before validation.
- Map 429 to `ProviderRateLimited`, retryable transport/408/appropriate 5xx to `TransientProviderFailure`, invalid key/model/request or malformed response to sanitized `ProviderUnavailable`. Integrate with the existing `GenerationCoordinator` deadline, cooldown, concurrency and optional failover policy. Keep secondary disabled for the chosen stack; same-provider duplicate retries can amplify rate limit and should be bounded.
- Extend `_provider_target` and diagnostics to carry correct `groq` and the actual safe model identity. Maintain injected deterministic adapters and local Ollama behavior for existing tests.

### 8.2 Grounded answer contract and eligibility

The existing service projects verified evidence into a limited task, the provider emits claims with citations and the application renders validated facts. Live model participation must be observable. For the interview, eligible responses should reflect actual model-produced, validated claim selections and clear human-readable presentation.

- Keep `prepare_provider_request` safeguards for matching request ID, authorized entities, active source identity/version, verified packing and eligible document/hybrid route. Structured-only questions can continue to use the reliable calculator. Document/generation eligibility and any exclusions must be visible in audit reasons.
- Verify source-reference claims and attendance-field claims separately. Extend status-evidence coverage and response rendering where needed so a remote-working evidence request communicates the status and cited rows clearly. Current source-reference rendering can reduce answers to citation lists when no field is explicitly requested. Add a bounded, validated status presentation contract when the request requires it.
- If implementing model-written prose, require that every displayed factual sentence be represented by a validated typed claim or approved template, and bind it to its supporting citation. Reject invented names/times/dates/statuses/percentages, unsupported explanations, added URLs/sources, false citation IDs or contradictory values. For the MVP, prefer the established typed claims plus natural deterministic formatting so the answer is grounded and the LLM actually participates in claim selection. Any free-form prose extension must have a separately tested validation contract.
- Validate citations against the exact evidence pack, per-row field equality, requested subject/date/status coverage, and conflicts. Do not let the model choose source file names or access scope; resolve public citations from server-owned records. Preserve structured calculations in hybrid responses. Keep limited confidence where retrieval was degraded and prevent the model from self-assigning a high confidence.
- Recheck source authorization and corpus revision immediately before final rendering, using the existing `complete_answer` re-fetch logic. If a document changed, reretrieve within the existing bounded retry rules and regenerate only for current eligible evidence or fall back. Ensure repeatable results on source replacement, stale cache, or concurrent ingest.
- On invalid claims, provider timeout, quota exhaustion, abstention, concurrency saturation or evidence change, retain the verified deterministic response if it is still current and authorized. If evidence is insufficient, return a controlled unavailable response with no fabricated citations. Record the specific fallback reason and actual attempt count.

**Gate:** a live eligible document question and eligible hybrid question produce successful Groq attempts with `rendered_by=generated`, validated citations and exact expected facts; invalid responses reliably fall back; structured-only questions remain correct with generation skipped intentionally.

Implementation evidence: [Phase 4 verification report](live-semantic-rag-phase-4.md).

## 9. Phase 5 — Audit, cache, resilience and operational documentation

- Extend the existing query audit/diagnostics (`app/audit/query.py`, `app/retrieval/diagnostics.py`, `app/api/routes/query.py`) to identify original route, normalized operation and rewrite outcome, embedding provider/model/version/dimension, collection, vector attempt/cache hit, candidate and selected counts, retrieval reasons, generation provider/model, attempt outcomes, validation result, rendering and fallback reason. Record durations and token usage if safely returned by APIs. Avoid recording raw prompts, response bodies, raw vectors, or secrets.
- Retain existing feedback and attestation reference semantics. Verify generated and deterministic answers produce valid references, feedback attaches to the correct request, scope and citation evidence, and provider tracing does not alter feedback authorization.
- In `app/stores/cache/search_cache.py`, include embedding identity, projection/instruction version, corpus and index readiness revision in vector cache keys. Verify model switches and reindex repair invalidate cached results. Rehydrate IDs from SQL under current scope on every hit, including date and employee filters. Cache exact scoped results independently. Do not cache provider failures as successful empty retrieval. Avoid storing raw question text or vectors in shared caches.
- Add safe handling of Redis outages, Qdrant outage/schema mismatch, SQL outage, external API outages and partial hybrid results. Existing structured-only queries must work independently of remote embedding/generation health when SQL is available. Degraded exact evidence can answer only where existing coverage rules are satisfied. Never describe a dependency error as proof that records do not exist.
- Establish a budget for the full request (rewrite, embedding, Qdrant and generation), accounting for the UI client timeout, API server and Docker service limits. Use bounded concurrent provider operations and avoid holding SQL transactions across external network requests. Use observed latency to set final timeout configuration; avoid unbounded retries or synchronous startup reindex.
- Update README and architecture notes to document hosted mode, required key names, model configuration, data projection, free/paid provider distinction, backfill/cutover, diagnostic interpretation, provider outages, rollback and deterministic mode. Keep existing local-mode instructions usable. Record the selected model IDs and actual index dimensions in the assessment evidence.

Implementation evidence: [Phase 5 verification report](live-semantic-rag-phase-5.md).

## 10. Conditional edges and failure-handling matrix

| Situation | Required handling and verification |
|---|---|
| Missing OpenRouter or Groq key; invalid provider/model | Fail the selected feature configuration clearly or report disabled/degraded as designed. No secret exposure, accidental fallback to incompatible vector space, or false claim of a live model call. |
| OpenRouter balance exhausted, 401/403/402, model removed | Stop futile retries, report sanitized provider/configuration error, retain safe keyword/SQL mode or verified deterministic response. |
| 429, network/DNS/TLS timeout, 5xx | Bounded backoff/cooldown within deadline; preserve existing fallback; test quota sharing between rewrite and generation. |
| Invalid embeddings, wrong dimensions, NaN, zero vector, incomplete batch | Reject entire invalid result or safely write only explicitly verified entries without marking completion; retry idempotently. |
| Collection exists with wrong vector schema or model identity | Refuse using it; build the correct distinct collection, verify schema and identity. |
| Migration crash or Qdrant write failure mid-document | Maintain committed SQL, incomplete semantic readiness, resumable idempotent writes and accurate counts. |
| Concurrent ingestion, superseded document or repeated backfill | Stable IDs, current version/revision checks, exact count verification, no duplicate attendance facts, no stale evidence. |
| No records on requested date or empty scope | Return controlled no-evidence response; skip expensive provider calls when no eligible search input exists. |
| Unknown employee, same name across entities, unauthorized entity | Local resolution and scoped filtering; clarification/unavailable without leaking another tenant's records or existence. |
| Dates ambiguous, invalid, inconsistent with `on_date`, reversed range | Preserve original local validation; ask for safe clarification or return unavailable. |
| Paraphrase, mixed case, hyphenation, typo or follow-up | Canonicalize supported concepts, preserve original date/employee constraints, test both UI/chat and direct query. |
| Negated, mixed, contradictory or unsupported status/request | Validate supported semantics or clarify; never reinterpret automatically as a broad positive status query. |
| High semantic score for irrelevant or adversarial content | Require explicit factual relevance and scope, validate residual intent and low-relevance negatives. |
| Candidate cap omits required employee, date, field or status | Coverage check fails or deterministic result clearly qualifies incomplete evidence. |
| Conflicting canonical records, missing clock, uncertain OCR | Preserve conflict/field validation and confidence policy; abstain or limit claims where applicable. |
| Prompt injection in query, text, OCR, or model output | Treat all as data; strict schemas and bounded projections; no tool invocation or permission change. |
| Fake citation, known citation with false data, cross-row claim | Reject generated result and use verified fallback. |
| Model abstains, truncates, returns invalid JSON or unsupported content | Skip retry unless justified by existing transient policy; deterministic fallback, accurate audit. |
| Corpus changes after model receives evidence | Revalidate and reretrieve boundedly, discard stale claims and references. |
| Redis outage, stale IDs or namespace changes | Bypass cache safely; current SQL authorization; no reuse across different embedding spaces. |
| Qdrant unavailable with valid structured/keyword facts | Existing limited-evidence/partial-hybrid policy; no generated unsupported claims. |
| SQLite/Postgres migration or SQL outage | Test both supported stores; fail safely, preserve existing data, no false provider diagnosis. |
| UI timeout/repeated submit/user changes entity | Total deadline shorter than client timeout; request-bound results, no cross-scope follow-up/cache leakage. |
| Restart or rollback after new data | Verify selected collection readiness and catch up records in the rollback index as needed. |

## 11. Phase 6 — Test strategy and concrete acceptance cases

### 11.1 Automated tests (offline by default)

Extend existing tests rather than introducing a parallel harness. Use realistic mocked provider HTTP envelopes and injected deterministic providers. Keep normal unit/integration/security tests independent of credentials, external network, paid API usage and Docker availability where already supported.

| Test area | Existing files and required additions |
|---|---|
| Embedding adapter and configuration | `tests/unit/test_semantic_embedding.py` — exact URL/authorization/model, document vs query instructions, role/projection version, response validation, batches, failure classes and key redaction |
| Vector indexing and migration | `tests/integration/test_vector_index.py`, `test_chunks.py`, `test_mixed_format_ingest.py` — 32-to-4096 migration, same-dimension different-model identity, cosine schema, marker migration, partial retry and concurrent/superseded documents |
| Quality and rewrite | `tests/unit/test_retrieval_quality.py`, `tests/integration/test_retrieval_acceptance.py`, `test_query_routes.py` — paraphrases, field aliases, model rewrite application, malicious/invalid rewrite, date and subject preservation, negative relevance, coverage and conflict cases |
| Cache | `tests/integration/test_search_cache.py` — cache model/projection/instruction/version isolation, cache repair invalidation, scope and stale hits, provider failure retry |
| Generation | `tests/unit/test_generation_provider.py`, `test_generation_coordinator.py`, `test_generation_validation.py`, `tests/integration/test_generation_boundary.py` — Groq payload and schema, validated live-shaped claim, timeouts, 429, concurrency, invalid citations, hallucinations, changed evidence, status rendering |
| Structured calculations | `tests/integration/test_structured_questions.py` — all existing calculations and hybrid numerical preservation, zero provider dependence for supported structured-only routes |
| Audit and feedback | `tests/integration/test_query_audit.py`, `test_feedback_reference.py`, `tests/unit/test_feedback_policy.py` — accurate provider identity/attempt/validation/fallback, no leaked credentials, correct feedback references |
| Security and UI | `tests/security/test_api_gateway.py`, `test_api_keys.py`, `test_chunk_isolation.py`, `test_csv_tenant_isolation.py`, `tests/integration/test_attendance_ui.py` — scope, injection, settings, both entry points and user-visible rendering |

Run focused suites after each phase, then `python -m pytest` using the project's installed test environment. Run existing assessment query, ingestion and export/feedback verifiers after the final Docker deployment. Record counts and exact failures; fix in-scope regressions and rerun until clean. Use dedicated regression tests for the reviewed semantic failure and model-space migration because existing tests did not catch them.

### 11.2 Live Docker end-to-end evaluation

Use the existing sample dataset and canonical SQL/source records as the oracle. Verify fixture dates and expected rows before asserting exact results. Run uncached queries through the actual configured Docker API and UI, capture request IDs and audit records. Re-run with cache enabled to prove correct hit behavior. For the live provider proof, use real configured endpoints with synthetic test data under the approved spending limit, not mocks. If keys, quota, network or payment block verification, preserve the failure reason and report the live gate as pending.

| Question or scenario | Expected criteria |
|---|---|
| Show check-in evidence for Arun Mehta on 12 March 2026 | Correct employee E002, date, source and check-in evidence; review expected CSV row 9, verify against fixture |
| When did Arun Mehta arrive on 12 March 2026? | 09:08, correct authorized citation, model attempt on eligible request |
| Who was present on 12 March 2026? Show source evidence | Exact structured result and matching evidence for supported employees, no numerical drift |
| What was average attendance for 9–13 March 2026? | Correct independently computed SQL average; structured-only route |
| Show evidence of employees working remotely on 9 March 2026 | Correct `work_from_home` records and citations, no `insufficient_relevance` for actual matching rows |
| Show WFH / telecommuting / home-based / remote-working evidence for the same day | Equivalent supported intent and evidence set; verify each separately |
| Show employees who worked remotely on a date with no records | Controlled unavailable, no fabricated facts or citations |
| Show Arun's evidence using tenant B or disallowed entity | No tenant A record, citation, name/ID or metadata leakage; query authorization before generation |
| Arrival evidence for unresolved employee, invalid date or ambiguous name | Clarification or controlled unavailable, no widened scope |
| Who worked remotely? subsequent date/employee clarification | Original status, scope and date preserved as applicable; conversation state scoped |
| Remote work policy or unrelated question; negated/multi-status requests | Correct supported interpretation or explicit unavailable/clarification, no arbitrary top-k answers |
| Prompt injection in requested text or sample evidence | Only approved evidence facts and authorized citations; no hidden commands or external retrieval |
| New supported file ingested after migration | 4096-vector indexing, current citations, correct readiness and no duplicate SQL rows |
| Superseded file or provider interruption during ingest | Old active status/citations handled correctly, retry completes target collection without duplicate facts |
| Provider outage in live-shaped controlled test | Verified deterministic fallback, appropriate reasons and limited confidence, no automatic paid provider surprise |
| Restart API and Qdrant, repeat key questions | Persistent index available and correct, no unexpected re-embedding or data loss |

### 11.3 Measure retrieval quality

Build a small labeled test set from actual authorized records, including exact matches, semantic paraphrases, date boundaries, unsupported requests and no-evidence cases. Record expected relevant chunk/record IDs independently from the embedding model.

- Compare token-hash baseline and Qwen 8B on the same queries, scope and corpus. Capture Recall@k (whether expected evidence is retrieved), Precision@k where labels are complete, reciprocal rank for single-evidence questions, accepted candidate coverage, citation exactness and end-to-end answer accuracy. Report per-case outcomes and aggregate counts rather than claiming benchmark scores from unrelated corpora.
- Calibrate any semantic thresholds or rank-fusion weights on a small development subset, and validate on held-out paraphrases/negatives. Do not overfit only the failing remote-working phrase. Require that exact identity/date checks remain strict.
- Track cold and warm latencies, rewrite and embedding attempts, generation attempts and success rate, fallback reasons, billed input/output token estimates and actual provider usage where available. Repeat selected live calls sufficiently to detect unstable behavior while staying within the agreed quota.

### 11.4 Hard sign-off criteria

- All reviewed positive questions answer correctly with legitimate citations. Relevant remote-working evidence is recovered for supported paraphrases, and negative/unavailable cases return controlled responses.
- 100% of active accepted demo chunks are verified in the selected 4096-dimensional, cosine-distance collection with correct embedding identity. No loss or duplication of attendance records or feedback data.
- At least one uncached eligible document query and one eligible hybrid query demonstrate real OpenRouter embeddings/Qdrant retrieval and live successful Groq generation in the audit trail. A generated audit event corresponds to validated claims and correct final rendering. Demonstrate the same pipeline for the remote-work regression.
- All labeled citation and claim checks pass. Zero cross-tenant/entity leakage, fabricated claims, false complete-coverage claims, or accepted stale source references in the evaluated security cases.
- Every previously supported tested structured attendance calculation retains its expected result. All applicable automated and existing assessment verification tests pass, or any environment-blocked test is identified with an explicit reason and remains unsigned.
- Provider outages and invalid outputs demonstrably fall back without crashing the application, exceeding bounded deadlines, or corrupting the index. Cache hits, restart, reindex resume and rollback checks pass.

Implementation evidence: [Phase 6 acceptance and Docker migration report](live-semantic-rag-phase-6.md). See also the [integrated Phase 1-6 corrective review](live-semantic-rag-review.md). The user approved the local-first evaluation followed by a separate Docker migration of the full local corpus, including existing feedback data.

## 12. Delivery sequence and artifacts

| Order | Deliverable | Dependency / completion evidence |
|---|---|---|
| 1 | Baseline, settings and data projection policy | Baseline test/run report, explicit hosted configuration |
| 2 | OpenRouter adapter and index factory wiring | Offline adapter tests and optional live vector smoke test |
| 3 | Safe backfill, readiness and versioned cache | Old/new collection inventory, complete scoped migration report and recovery proof |
| 4 | Canonical query semantics and Groq rewrite | Remote-work regression, paraphrase/negative and constraint tests |
| 5 | Groq grounded generation | Validated model claims, correct provider diagnostics and fallback tests |
| 6 | Docker integration and governance verification | Actual model calls, citations, tenant isolation, regression and restart outcomes |
| 7 | Final assessment readiness report | Test totals, labeled quality results, live request IDs, configuration/model metadata, known limits and unresolved blockers |

Implementation checkpoints are independently testable. Phases involving remote APIs can be developed with fixtures while credentials are pending. Do not declare the live pipeline complete until the final gate is satisfied. Keep the assessment demo configuration reproducible from documented setup commands, secret placeholders, and existing sample data.

## 13. Requirements traceability and implementation completion checklist

Use this checklist to track implementation evidence. A completed code change, a successful mocked test and a successful live deployment are distinct milestones. Record the commit or test run and the live request IDs alongside each completed requirement.

| ID | Requirement | Implementation phases | Evidence required to close |
|---|---|---|---|
| RAG-01 | Replace token-hash embeddings in the selected deployment | 0–1 | Actual OpenRouter embedding response, correct model identity and 4096 finite vector components |
| RAG-02 | Regenerate the existing searchable corpus | 1–2 | Expected-versus-indexed scoped chunk manifest, complete cosine collection, unchanged attendance counts and verified resume |
| RAG-03 | Improve query interpretation and rewriting through Groq | 3 | Validated live rewrite of an otherwise unresolved supported paraphrase, preserved original query constraints, offline malformed-output tests |
| RAG-04 | Fix remote-working evidence retrieval | 3 | Source-verified answer for 9 March 2026 and equivalent paraphrases through both supported API entry points, plus negative controls |
| RAG-05 | Enable live grounded LLM generation | 4 | Live Groq request, accepted validated claims, generated rendering and correct citations on eligible document and hybrid questions |
| RAG-06 | Preserve numerical accuracy and source integrity | 3–6 | Structured regression suite, independent calculation comparison and exact citation/claim tests |
| RAG-07 | Enforce access control throughout hosted retrieval and generation | 0–6 | Tenant/entity isolation, outbound projection and prompt-injection tests, current-source revalidation |
| RAG-08 | Handle provider and data-store failures safely | 1–6 | Fault-injection matrix, bounded latency, accurate fallback reasons, consistent metadata/index state |
| RAG-09 | Preserve behavior after restart, retry and configuration change | 2, 5–6 | Persistent Docker index, cache namespace checks, reindex recovery and tested rollback |
| RAG-10 | Demonstrate actual end-to-end RAG execution | 6 | Uncached live requests, stage-level audit evidence, measured retrieval quality and final acceptance report |

For the live trace, capture a sanitized record of the rewrite decision, query embedding invocation, vector search collection and eligible candidate IDs, canonical evidence selection, context/citation coverage, generation invocation, validation and final rendering. A cache hit alone cannot establish the hosted embedding service worked. A deterministic fallback alone cannot establish Groq generated a grounded response. Include at least one test where semantic retrieval is necessary to find the relevant evidence, and at least one where exact filters prevent a semantically similar but incorrect record from being used. Run these against the actual Docker application after a restart as well as during initial cutover.

Before handing off the implementation, verify that key availability and provider balances are accurately reported, all migration and verification commands are documented, and no migration remains partly complete. If any check is blocked, list it explicitly with the dependency or failure reason and the remaining verification needed. These are implementation acceptance conditions and must be evaluated with the actual code and deployment.

## 14. Provider references

- [OpenRouter Qwen3-Embedding-8B model and embeddings API](https://openrouter.ai/qwen/qwen3-embedding-8b)
- [Qwen3-Embedding-8B model card and query instructions](https://huggingface.co/Qwen/Qwen3-Embedding-8B)
- [Qwen3 embedding and reranking research](https://arxiv.org/abs/2506.05176)
- [Groq Qwen 3.8 27B model](https://console.groq.com/docs/model/qwen/qwen3.8-27b)
- [Groq API reference](https://console.groq.com/docs/api-reference)
- [Groq structured outputs](https://console.groq.com/docs/structured-outputs)
- [Qdrant retrieval-augmented generation architecture](https://qdrant.tech/articles/what-is-rag-in-ai/)

Recheck provider-specific availability, request schemas, model limits, pricing and quota at implementation time.
