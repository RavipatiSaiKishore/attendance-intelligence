# Phase 1 — OpenRouter learned embeddings

## Scope and assessment alignment

Implemented the hosted embedding adapter and the vector-index integration from [Phase 1 of the plan](live-semantic-rag-implementation-plan.md). The supplied assignment was re-read. Its requirements for synthetic data, pre-retrieval scope enforcement, a semantic vector index, configurable providers and defensible citations govern this implementation. The user approved local-first embedding creation only; the Docker deployment and existing collections were not switched or reindexed. Full local corpus migration belongs to Phase 2, followed by relevance and generation improvements in Phases 3 and 4.

## Implementation

- `OpenRouterEmbedder` uses the fixed HTTPS embeddings endpoint, the exact Qwen3-Embedding-8B model and 4096 float dimensions. It pins DeepInfra with fallback disabled and data collection denied, to keep the embedding space consistent and avoid routes that permit data collection. DeepInfra is listed at $0.01 per million input tokens as of the review. Model and upstream names in the returned envelope are compared case-insensitively when present. [Model listing](https://openrouter.ai/qwen/qwen3-embedding-8b), [embedding API](https://openrouter.ai/docs/api/api-reference/embeddings/submit-an-embedding-request), [provider routing](https://openrouter.ai/blog/insights/model-routing/).
- Separate document/query roles use typed projections. Only normalized canonical status, approved clocks and finite hours between 0 and 24 are sent for documents. Queries use fixed attendance vocabulary and a retrieval instruction, retaining names, IDs, raw text, source paths, scope and dates locally. Department labels stay local in this version. Unsupported residual intent is still subject to the existing relevance gate. Phase 3 will improve rewrite and relevance semantics.
- Empty/oversized inputs, inactive or unaccepted records, malformed response structure, incorrect model/provider, invalid dimensions/indices, nonnumeric, nonfinite and all-zero vectors are rejected. Requests and response envelopes are bounded. Permanent authentication, credit, access and model errors stop immediately. Transient errors permit at most one bounded retry within the configured deadline, with jitter and numeric Retry-After support. Sequential single-item requests were chosen for the small demo corpus; batch support is unnecessary to complete Phase 1.
- A document-space identity incorporates provider, model, dimensions, cosine metric, upstream and projection version. The cache identity additionally includes query instruction/version. Qdrant stores identity and projection version in point payload, checks complete scoped coverage before a hosted query embedding, validates collection dimensions/distance and repairs missing or mismatched points idempotently. Exact SQL scope filtering and post-search hydration remain in place. No token-hash fallback is mixed into the semantic space.
- API and backfill factory calls use the same settings. Health reports collection name, dimension and embedding attempt count without provider requests. Operator-only `VectorIndex.last_search_diagnostics` records bounded expected/indexed counts and returned rank/score information for the most recent search; these scope counts are not exposed in public health. Full model-specific migration readiness markers and reindex/cache cutover remain Phase 2 work.
- The optional `QDRANT_PATH` setting enables an embedded persistent Qdrant directory for the local Streamlit/API demonstration. It is mutually exclusive with `QDRANT_URL`. With neither setting, the existing in-memory mode remains available. The backfill command accepts either persistent option. Because embedded Qdrant holds a directory lock, stop the local API during offline backfill; reopen the same directory after validation. The actual demo path and corpus migration are deferred to Phase 2.

## Live local verification

The authorized local smoke probe used a synthetic work-from-home fact. An initial response was rejected because the returned model name was `Qwen/Qwen3-Embedding-8B` whereas the request used lowercase. A second diagnostic request confirmed the response was HTTP 200, DeepInfra, 4096 dimensions, index 0, and six input tokens. Validation was corrected to match the exact model/provider case-insensitively. The corrected adapter then generated a synthetic document and a query embedding and stored/searched the document in a disposable persistent Qdrant directory. The client was closed and reopened before querying.

| Check | Observed |
|---|---|
| Document vector | 4096 values |
| Query vector | 4096 values |
| Persistent cosine search after reopen | 1 expected hit |
| Cosine score | 0.5327 (single synthetic pair, not a corpus threshold) |
| Successful final smoke calls | 2 |
| Input tokens from final smoke | 36 |
| Additional diagnostic input tokens | 6; first rejected response usage was not recorded |

No provider key, raw vector, attendance identifier, or raw source text was printed. No credits were purchased or topped up and no OpenRouter request was made inside Docker. The actual local key supported these requests; account balance was not queried. The temporary Qdrant directory was independent of the application corpus.

## Tests and next phase

Focused test run passed 81 tests covering embedding transport, configuration, vector index, cache and retrieval acceptance. The persistent Qdrant test uses an injected hosted transport and exercises scoped retrieval, idempotent backfill and rejection of incomplete index coverage before a provider call. The full regression suite passed 403 tests, including the additional failure and retry checks. After adding the local persistent directory setting, the final focused provider/configuration/vector-index suite passed 45 tests, including reopening a persistent factory-created collection. The existing Starlette TestClient deprecation warning remained.

The default local configuration remains active until Phase 2 verifies the new semantic collection and migration. Do not enable hosted query traffic against an incomplete corpus. The next phase will locally regenerate the existing approved synthetic document vectors, verify exact scoped IDs, persist the new collection for Streamlit, and test local cutover and rollback. Docker hosting remains deferred.

**Phase 1 status:** adapter, scoped index integration, local persistence support, live synthetic smoke test and regression checks complete. Existing corpus migration remains Phase 2.
