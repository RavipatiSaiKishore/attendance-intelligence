# Integrated Phase 1-6 RAG review

## Scope

Reviewed the completed implementation against the [live semantic RAG implementation plan](live-semantic-rag-implementation-plan.md) and the supplied AI Assignment Document. The assessment requires authorized retrieval, grounded and validated responses, confidence and controlled fallback, correct structured arithmetic, auditability, and governed feedback. The local synthetic demo and the separate semantic Docker deployment were used for verification.

## Findings and corrections

| Phase | Finding | Correction and regression coverage |
| --- | --- | --- |
| 1, 2 | Hosted readiness and cached searches could trust correctly labeled points containing invalid vectors. | Verify stored dimensions, finite values and nonzero learned vectors on live readiness checks. Include a cosine-direction fingerprint and the write revision in the readiness manifest. A corrupt zero vector invalidates the cached result; a material direction change invalidates the ranking. |
| 1, 4 | Provider JSON envelopes could contain ambiguous duplicate keys, unexpected model identities, error envelopes or function calls. Extremely small embedding components could all underflow to zero in float32. | Strictly decode hosted JSON, verify declared model/provider identities and response shape, reject ambiguous envelopes and underflow vectors, and enforce response bounds and the post-stream deadline. |
| 2 | Backfill of an older model collection could retain points from documents superseded while a different model was selected. | Within the authorized backfill scope, prune known superseded documents after writing active evidence. The regression verifies correct point counts and resumable repeat backfill. |
| 3 | The same employee ID could appear in multiple authorized entities. Name matching could collapse those identities, and a structured present count could undercount them. | Resolve name matches using the entity and employee ID together. Require an entity selection when a target ID is reused, and count grouped entity/employee/day facts. Distinguish duplicated employee identifiers in roster displays. |
| 3, 5 | In-place canonical record corrections could leave cached keyword results and chunk names stale. | Rehydrate the current canonical employee name and conservative extraction confidence, search the canonical name directly, and include scoped record facts and searchable chunk membership in the corpus revision. Check source identity, location and entity when revalidating generation evidence. |
| 3, 4 | A candidate limit or context limit could omit requested evidence, and mixed-field deterministic answers could omit a requested status, name or department. | Check complete coverage of explicit subject, status and field requests against authorized canonical attendance. Return a controlled evidence-limit or incomplete-coverage response when the request cannot be fulfilled. Label generic samples as partial and make those samples ineligible for generated presentation. Display the requested field values in deterministic fallbacks. |
| 3 | Residual keyword relevance could ignore an explicit restriction on a named or field-specific request. | Require all residual terms for explicit subjects, statuses and fields. Reject unsupported exclusion and negation clauses before searching. |
| 4, 5 | Provider rejection audits did not distinguish HTTP rejection, transport and malformed-response failures. A worker could count an expired pre-dispatch attempt as dispatched. | Preserve safe bounded failure codes, skip pre-dispatch deadline expirations and request-local repeats of failed vector searches. Keep shared cache results limited to successful retrievals. |
| 5 | Hosted query rewriting or embedding could run before an audit start was durably committed. | Commit the start event before hosted retrieval or rewrite dispatch. An unavailable audit store causes a controlled HTTP 503 before any hosted dispatch. The terminal event contains the resulting evidence references, outcomes and provider attempts. |

The local live test exposed an additional numerical edge after introducing a raw vector digest. Qdrant's in-process cosine implementation rescales stored vectors during searching, with observed maximum component changes below 1e-8. An exact byte digest caused a false corpus-change rejection. The corrected fingerprint uses the normalized cosine direction rounded to six decimal places, and passed three consecutive searches over the real stored vectors as well as the dedicated regression test. This retains detection of invalid vectors and material changes to ranking while the write revision detects ordinary index updates.

The retrieval version is now `context-v3`. The existing embedding model, collection identity, dimension, distance, and outbound data projection are preserved. The review made three local query embedding HTTP calls in total (including the corrected retest) and one Docker hybrid query embedding HTTP call. No documents were re-embedded and no new credits were purchased.

## Automated verification

- Full offline suite before the additional cosine-direction regression: 472 passed, one OCR test deselected.
- Isolated OCR regression: one passed.
- Final vector-index and cache regression suite following the cosine-direction fix: 29 passed, including the new regression. Across these runs, 474 distinct tests passed.
- All three original assessment verifiers passed after the Docker rebuild (ingestion, query scenarios, and export/feedback full rehearsal).
- The final focused provider-error and canonical-name tests passed (8 tests). The final canonical-confidence correction passed the complete query-route, vector-index and cache suites (129 tests).
- The isolated OCR run avoids memory contention with the larger suite on this Windows machine. One local verify-only attempt also encountered OpenBLAS memory allocation failure while the full suite was running. The local inventory was successfully verified after the suite completed.

## Live verification

| Environment and scenario | Result | Request ID |
| --- | --- | --- |
| Local check-in evidence across the date, vector-only | Five expected citations and check-in values, validated Groq generation | `c91968e8-557f-43ec-be0a-54ccf8c99d98` |
| Local remote-working evidence | Correct work-from-home source, validated Groq generation | `7d909324-8698-44de-9b8e-c9ae9a36fbb7` |
| Local tenant B asking for tenant A employee | Unavailable, zero citations, zero generation dispatches | `6348e243-0cb1-49bf-bd2a-427b028bc565` |
| Docker present roster and source evidence | Five expected citations, correct structured roster, validated Groq generation | `91d2a1cb-fda0-492c-ab33-d58f5c0b2e6f` |
| Docker average attendance | 24 of 30 expected days, 80%, zero generation dispatches | `76e756a2-2a3d-4762-9384-1866ab3bc423` |
| Docker tenant isolation | Unavailable, zero citations, zero generation dispatches | `946d7426-d021-4896-a2a8-cf3a432d88ef` |

Both deployments retain seven active documents, 243 attendance records and 241 accepted searchable chunks. All 241 points were verified in each of the 4096-dimensional semantic and 32-dimensional baseline collections, including actual stored vectors and payload identity. The rebuilt Docker API reported the database, Qdrant and cache up, the learned index ready and Groq configured. The Streamlit container returned HTTP 200 on its health endpoint. Docker application images were rebuilt using the existing dependency images and the separate semantic deployment's existing database and vector volumes. After the final confidence correction, the local verify-only command reconfirmed 241/241 learned points with zero provider calls. The refreshed Docker API and Streamlit health endpoints passed with the learned index ready and zero embedding dispatches since the rebuild.

The local audit report for the first failed clock query is retained in `build/review-local-live.json` along with the passing remote and isolation checks. The corrected live clock result is in `build/review-local-clock-retest.json`. The Docker result is in `build/review-docker-live.json`.

## Remaining operational constraints

Free-tier provider availability, account credits, rate limits and upstream model rejection remain external conditions. The application returns verified deterministic evidence or a controlled unavailable response depending on available evidence. Provider rejection diagnostics are sanitized. Explicit evidence requests exceeding the context limit ask for a narrower scope. The review confirmed the existing synthetic assessment corpus and tested representative live routes.
