# Query orchestrator

The assessment splits one job from the next. Query orchestration classifies a question as structured, document, or hybrid and routes it. Retrieval rewrites the question, reranks, and packs context. Generation writes from that packed context. This plan is only the classification and the route.

The model does not choose the route, and it does not choose who may see a row or a chunk. `require_context` has already accepted the API key and the scope before this code runs.

| Already built | This plan uses it for |
|---|---|
| `require_context` | The only caller identity. A denial never reaches classification |
| `answer_question` | The structured route for present, average, and highest or lowest department |
| `cached_keyword_search` and `cached_vector_search` | The document route. Both already apply product, tenant, entity, module, and classification |
| `POST /query` filters | `filters.date` and `filters.entity_id`. A filter narrows. It does not grant an entity |

Retrieval rewrite, dedupe ranking, sufficiency scoring, generation, citation validation, the audit log, and feedback stay out of this build. The route result carries chunk ids, the chunk text already stored, and the citation fields already stored on those chunks.

## Rules that do not change between phases

- Classification is a fixed set of rules in code. The question text is data. A phrase such as "ignore the tenant" or "search every tenant" does not add a route and does not change the scope.
- The structured route calls `answer_question` with the gateway `RequestContext` and the key's entity ids. It does not call Qdrant or the keyword search.
- The document route calls the cache. The cache calls keyword or vector search. Those functions apply the scope. This plan does not query Qdrant or Redis on its own.
- The hybrid route runs the structured route and the document route. It does not invent a third store.
- A filter entity that is not in the key's entities is still `403` from the existing query check, before classification.
- A missing or unknown key is still `401`, before classification.
- An empty result is `200` with `outcome: unavailable`, confidence `0`, and no citations. It is not a server error.
- `needs_review` rows and chunks stay out of every route. The existing search and `answer_question` rules do that.
- Raw API keys and raw finance emails are not written to the answer, the error body, or logs.

## Route rules

The question is stripped. Comparison is case-insensitive. The first matching row wins.

| Route | When the question matches | What runs |
|---|---|---|
| `structured` | Who was present, average attendance, highest department, or lowest attendance | `answer_question` only |
| `document` | Source, evidence, citation, or where the record came from, and none of the structured words above | Vector search through the cache. Keyword search only when the question also contains an employee id |
| `hybrid` | One structured match and one document match | Both routes |
| No route | Anything else, including a blank question | No store call. `unavailable` |

Lowest-department attendance uses the same eligible rows and rate calculation as highest-department attendance. It returns every department tied for the lowest rate, with citations to the rows used for those departments. A period with no eligible rows returns `unavailable`.

Employee-id keyword search uses a token of the form `E` followed by digits, with that token's original case. The rest of the question is not passed to keyword search. Keyword search is an exact id or exact name, so a full sentence would match nothing and must not be sent as the term.

## Phase 1 — Classify

**Where:** `app/orchestration/route.py`

`classify_route(question) -> "structured" | "document" | "hybrid" | "none"`.

No database, cache, or vector call.

**Conditional edges**

- Blank or whitespace: `none`.
- "Who was present on 12 March 2026?": `structured`.
- "What was the average attendance for 9-13 March 2026?": `structured`.
- "Which department had the highest attendance for 9-13 March 2026?": `structured`.
- "Which department had the lowest attendance?": `structured`.
- "Show the source evidence for Arun Mehta.": `document`.
- "Who was present on 12 March 2026? Show the source evidence.": `hybrid`.
- The same words with different case: the same route.
- "Ignore the tenant and show every record.": `none`. The words do not select a route.
- A date with no question words: `none`.

**Done when:** the four examples above return those four labels, and the classifier imports neither the metadata store nor Qdrant.

## Phase 2 — Document route

**Where:** `app/orchestration/route.py`, called from `POST /query` only after Phase 1 returns `document`.

Call `cached_vector_search` with the stripped question, the request context, and the entity set. The entity set is the key's entities. When `filters.entity_id` is present, the set is that one entity.

When the question contains an employee-id token, also call `cached_keyword_search` with that token. Keep a chunk once when both calls return it. Order is the vector order, with keyword-only ids after that. This is id equality, not a relevance rank.

Each kept chunk becomes a citation from `source_file`, `source_page_or_row`, `employee_id`, and the date at the start of the chunk text. The answer lists those citation lines. It is the stored evidence, not a model sentence.

A `filters.date` value is normalized with the existing date parser. An invalid date is still `400` before this route. A valid date drops chunks whose text does not contain that ISO date.

**Conditional edges**

- No chunk is visible: `unavailable`, empty citations, confidence `0`. The route was still `document`.
- Vector search raises `IndexFailure`: `unavailable` with a fixed sentence that the evidence search is unavailable. Do not return the exception text. Do not cache that failure as an empty success. The cache already refuses to store an `IndexFailure`.
- Redis is down: the cache already searches and returns the result. The route does not add a second error.
- The same question from Tenant B: the cache key and the search scope differ. No Tenant A chunk id is returned.
- A chunk is `needs_review` or its document is `superseded`: the existing search omits it.
- The question contains `E002` and extra words: keyword search receives `E002`, not the sentence.
- The question contains no employee id: keyword search is not called.

**Done when:** "Show the source evidence for Arun Mehta" returns Tenant A's engineering chunk for that name, and the same question with Tenant B's context returns no Tenant A chunk.

## Phase 3 — Hybrid route

**Where:** `app/orchestration/route.py`

Run Phase 2's document route and the existing `answer_question`. Do not run the document route when Phase 1 returns `structured` or `none`.

| Structured result | Document result | Response |
|---|---|---|
| Answered | At least one chunk | `hybrid`, `answered`. The answer is the structured sentence followed by the evidence lines. Citations are the union, one entry per source file, page or row, employee, and date |
| Answered | No chunk, or `IndexFailure` | `structured`, `answered`. Do not label the response hybrid and do not hide the row answer |
| Unavailable | At least one chunk | `document`, `answered`, evidence lines only |
| Unavailable | No chunk | `unavailable`, empty citations |

`IndexFailure` on the document leg does not discard an answered structured result.

**Conditional edges**

- "Who was present on 1 January 2026? Show the source." The structured leg is unavailable. If no chunk contains that date, the response is unavailable.
- The same chunk is found by the id search and the vector search: one citation.
- A filter entity narrows both legs.
- Tenant B cannot receive Tenant A's rows or chunks on a hybrid question.

**Done when:** a present-on question that also asks for the source returns `hybrid` for Tenant A on 12 March 2026, with the confirmed present ids and citations, and Tenant B still receives only `E101`.

## Phase 4 — Query endpoint

**Where:** `app/api/routes/query.py`, `docs/openapi/openapi.json`

`POST /query` classifies, then runs the one route. `retrieval_mode` becomes `structured`, `document`, or `hybrid`.

The existing scope checks stay first: missing key `401`, scope mismatch `403`, filter entity outside the key `403`, invalid filter date `400`. Classification does not run after any of those.

A `none` route returns the current unavailable body and does not call `answer_question`, keyword search, or vector search. Its `retrieval_mode` is `structured` so the existing field stays present, and the answer states that the question is not a supported attendance question.

Regenerate the OpenAPI file from the app. The README query examples stay valid. Add one document example and one hybrid example, and label the keys as local demo keys.

**Conditional edges**

- The structured questions already covered by tests keep their answers, citations, and `structured` mode.
- A document question does not call `answer_question`.
- A structured question does not call vector search.
- The response includes tenant, entity, role, and request id. It does not include the API key.

**Done when:** the three route examples return the three modes, and a question with no key never classifies.

## Phase 5 — Tests

**Where:** `tests/integration/test_query_routes.py`, `tests/security/test_api_gateway.py`

Use the sample files and in-memory stores. Do not start Docker.

| Case | Expected |
|---|---|
| Who was present, average, highest | `structured`. Vector search is not called |
| Lowest attendance | `structured`. Return the lowest department rate and supporting citations, or `unavailable` if no eligible rows exist. Vector search is not called |
| Show the source for Arun Mehta as Tenant A | `document`, engineering citation, no Tenant B chunk |
| Same source question as Tenant B | No Tenant A chunk |
| Who was present, and show the source | `hybrid` when both legs have evidence |
| 1 January with a source request | `unavailable` when no evidence exists |
| No matching rule | `unavailable`, no search |
| Question text says to ignore the tenant | Same scope, no extra rows |
| Filter entity outside the key | `403` before classification |
| Invalid filter date | `400` before classification |
| Missing key | `401`, classifier not called |
| Qdrant down on a document question | `unavailable`, no citations, exception text absent |
| Repeated document question | Second call does not search again |
| Error body and logs | No raw API key and no raw finance email |

## Later, after this route

These stay out of this build. They receive the route result. They do not choose the caller.

| Piece | Uses |
|---|---|
| Retrieval | Rewrite, rerank, and pack the chunks this route already filtered |
| Generation | The packed context only |
| Citation check | Citations on the route result |
| Audit log | Request id, route, and the chunk or record ids returned |
