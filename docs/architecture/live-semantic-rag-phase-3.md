# Phase 3 — Semantic query understanding and hybrid relevance

## Scope and assessment alignment

Implemented [Phase 3 of the RAG plan](live-semantic-rag-implementation-plan.md) against the local Streamlit/API configuration. The supplied assessment was re-read for its requirements to rewrite queries, apply access filters before retrieval, combine structured/vector/keyword retrieval, check sufficiency, cite actual records, and return controlled unavailable responses for insufficient or conflicting evidence. Only the previously approved synthetic local attendance corpus was used. No Docker configuration, semantic document collection identity, or corpus migration was changed.

## Design and implementation

### Canonical concepts and scope

- `app/domain/concepts.py` defines pure shared status and field patterns used by intent classification, query preparation, lexical relevance and the outbound query embedding projection. The remote-work vocabulary includes working from home, working remotely, WFH, telecommuting, remote work, remote workers and home-based work. Clock and duration wording uses shared field patterns. Original query text, dates, employee IDs/names, department and authorization context remain local. A source-evidence request for an explicit non-present status takes the document route; ordinary status lists still use the canonical structured route. Existing numeric attendance calculations and the historical grouped absence behavior are retained.
- Negation, mixed incompatible statuses, unsupported policy questions, and exclusions produce controlled unavailable responses. Explicit employee resolution, date validation and local scope checks remain in place. An unsupported or unknown request cannot become permission to search outside the original scope.
- An exact SQL status lookup now complements learned vector retrieval for document status evidence. The retrieval layer uses the same accepted-record scope filters as existing retrieval. For status rosters, it compares selected evidence with authorized canonical matching employee/entity/day facts, including required fields and residual lexical terms. Missing coverage or excessive packed evidence produces an unavailable result rather than an apparently complete list. The lexical gate still rejects residual unsupported words; known status synonyms satisfy the status requirement. Existing conflict checks and source identity validation remain in effect.
- Vector rank still provides a deterministic ordering signal and exact employee/status evidence remains independently verified. Existing hybrid present/calculation behavior is preserved, including the structured fallback when its vector leg fails. No similarity score is interpreted as a probability. The Phase 3 labeled results below establish positive and negative answer correctness; corpus-wide ranking/threshold evaluation remains part of the final evaluation phase. No new arbitrary cosine cutoff was introduced.

### Groq-assisted interpretation

`app/orchestration/semantic_rewrite.py` uses the existing Groq chat API on the selected Qwen 3.8 27B model for bounded interpretation of supported evidence paraphrases beyond the deterministic aliases. The versioned schema returns one constrained concept (`work_from_home`, `check_in`, `check_out` or `other`); the service applies only the corresponding locally approved phrase substitution. The supported cue families include performing/carrying out duties from a residence and signing in/out. The model cannot introduce employee identity, dates, authorization, arbitrary query text or a route change. Local preparation runs before and after the proposed substitution and checks that original subject/date constraints and route agree. Unrecognized, ambiguous, conflicting, malformed or unavailable hints leave the verified local path available; unsupported residual wording remains unavailable.

The actual outbound question uses the existing allowlisted vocabulary projection with non-vocabulary details replaced by placeholders. `groq_chat` shares a two-slot concurrency limit and a rate-limit cooldown between intent classification and rewrite calls; it uses fixed HTTPS, bounded generation tokens, timeout, response-size and JSON validation. The rewrite is evaluated once at the authenticated `/query` entry point and reused on retrieval refresh; the Streamlit resolver routes explicit evidence questions to that entry point without reclassifying them. The query audit retains the original question for feedback and records the rewrite version, outcome, attempt status, provider and model when applicable. Phase 4 must connect future grounded-generation calls to shared quota-aware dispatch where appropriate; this phase does not enable grounded generation.

### Cache and persistence

The hosted vector cache key uses the minimized semantic query projection plus existing authenticated scope, employee/date filters, model and verified point revision. Equivalent paraphrases therefore reuse the same ranked chunk IDs without additional embedding calls while each original question still undergoes independent local relevance and coverage validation. The query projection version and retrieval audit version were advanced; the document projection and collection identity are unchanged, so no re-embedding of the 241 verified documents is required. No keys or raw provider responses are exposed to the UI/audit.

## Actual local provider verification

The normal authenticated API was instantiated in a local process using the real `.env`, persistent 4096-dimensional Qdrant collection and actual Groq/OpenRouter APIs. Health reported `ready`. Canonical SQL identified one remote-working fact on 9 March 2026 for E002, tenant A / ENT-ENG. Each positive case returned that employee and date with a citation. The same six deterministic paraphrases were passed through the Streamlit resolver; it returned the original question with no clarification and no duplicate cloud intent call. The model-assisted case made a genuine Groq call and returned an accepted hint in the audit.

| Question wording for 9 March 2026 | Expected / observed | Request ID |
|---|---|---|
| working remotely | E002 / answered | `598c1f47-26fb-4190-82c5-40375c8bd956` |
| working from home | E002 / answered | `5215a2d3-1d1f-4d39-be14-f8d7bb2c7849` |
| WFH | E002 / answered | `22bb668e-f239-492a-a454-6206e1f19540` |
| telecommuting | E002 / answered | `6688ab91-8f41-438e-9e99-6080131d29cf` |
| remote work | E002 / answered | `d268a506-d5d7-47df-8152-83ae518eaa4f` |
| home-based work | E002 / answered | `12018ebf-6a0f-4da1-a070-c3b1436e83f6` |
| carrying out duties from their residence | E002 / answered; Groq rewrite applied | `66d0996c-328d-47df-9e5b-94f5410fa5e3` |
| not working remotely | unavailable, no citations | `915e33f7-3d81-4ca3-87f6-da708c55a38c` |
| present or remote | unavailable, no citations | `5c8ee018-70f6-4a77-ab5b-a9eb2348ffc9` |
| remote work policy | unavailable, no citations | `2b3ebbe4-d575-4f39-8952-91772762f936` |
| working remotely except Arun | unavailable, no citations | `fc55682c-b873-4ed0-ab8a-ed2ac3068762` |
| remote evidence on 9 March 2025 | unavailable, no citations | `538b4513-821e-431f-b670-d0b377e42979` |
| Tenant B asks for Arun's remote evidence | unavailable, no citations | `27aa1e6b-a9d9-44cd-9f5f-b30c297887e0` |

All seven positive cases returned the labeled fact and all six negative cases produced zero citations. This is 13/13 correct outcomes for the targeted labeled set. The entire set used **one OpenRouter query embedding (28 input tokens)** and **one live Groq rewrite**. Six equivalent positive queries reused the initial semantic cache entry. No negative query made an embedding call. No document embeddings were regenerated. The observed result resolves the original `insufficient_relevance` remote-working regression. The live generation provider remains disabled as planned until Phase 4; these answers are verified deterministic renderings of retrieved evidence.

After adding the final local subject/date prevalidation before Groq dispatch, a fresh local API instance repeated the dense retrieval probe and Groq-assisted question. The pure vector search returned six authorized candidates within tenant A / ENT-ENG and the 9 March date, including the expected remote-working row at rank 1 (cosine score 0.6176). For this single labeled query, Recall@1 and reciprocal rank are both 1.0; these values are not a corpus-wide quality estimate. The subsequent Groq rewrite produced the correct E002, 9 March, row 3 citation (`b6130ad9-8fb9-4cdf-b72a-0c418eafc9b1`) using the already cached query vector. This second check used one additional OpenRouter request (28 input tokens) and one Groq rewrite. Across both live runs, only two query embeddings and two Groq rewrites were made.

## Automated verification and remaining work

The focused regression run passed 195 tests, covering query routing, structured questions, relevance selection, scope, audit, embedding contract and model rewrite validation. During development the store-independent classifier test was updated to allow the new pure domain vocabulary module; it still prohibits store access. Hybrid fallback was preserved after a regression test identified an overly broad exact-status fallback. The full offline regression suite passed 428 tests. After the final pre-dispatch subject/date validation and its API regression test were added, the focused rewrite, query route, vector/cache, query audit and Streamlit UI test suite passed 141 tests. The existing Starlette TestClient deprecation warning remained. Tests cover the direct clock paraphrase, shared rate-limit cooldown, cache equivalence, residual intent rejection, roster packing limits and prevention of Groq dispatch for unknown or out-of-scope subjects and absent dates.

The current Phase 3 implementation deliberately limits the cloud rewrite contract to recognized cue families rather than allowing arbitrary free-form rewritten queries. Unsupported constraints remain unavailable. The final local demo will require Phase 4 live grounded generation, and later phases will verify broader provider failures, final UI walkthrough, retrieval quality, and assessment sign-off. Docker remains deferred.

**Phase 3 status:** complete for the scoped local implementation. The targeted remote-work regression, live model-assisted rewrite, exact status/field coverage, semantic cache and negative cases have passed. The document index is retained without re-embedding.
