# Phase 2 — Local corpus migration and cutover

## Scope and authorization

Implemented [Phase 2 of the plan](live-semantic-rag-implementation-plan.md) with the user's local-first constraint. The supplied assessment was re-read for its idempotency, traceability, semantic indexing, synthetic-only data and pre-retrieval isolation requirements. The user explicitly confirmed all 241 accepted local chunks are synthetic assessment data and approved both local migration and switching `.env` after verification. Docker and its 41-point corpus were excluded from the migration.

## Baseline and recovery protection

The local database is `attendance.db` (SQLite). The previous embedding provider was token hash with an in-memory index. There were 7 active documents, 243 attendance records and 243 chunks, including 241 active accepted searchable chunks and two not accepted for retrieval. The inventory spans both configured tenants and every permitted entity.

| Tenant/entity | Active documents | Accepted searchable chunks | Distinct hosted projections |
|---|---:|---:|---:|
| tenant_a / ENT-ENG | 6 | 231 | 29 |
| tenant_a / ENT-FAC | 0 | 0 | 0 |
| tenant_a / ENT-FIN | 0 | 0 | 0 |
| tenant_a / ENT-HR | 0 | 0 | 0 |
| tenant_a / ENT-REC | 0 | 0 | 0 |
| tenant_b / ENT-SALES | 1 | 10 | 9 |
| Total | 7 | 241 | 38 |

Created `build/phase2-attendance-20261219-165210-648473.sqlite3` using the SQLite online backup API before migration. Backup integrity was `ok`, with 243 records. The destination `build/local_qdrant` did not previously exist; free disk space exceeded 331 GB. The legacy in-memory index had no persistent snapshot, so the legacy token-hash collection was rebuilt first in the new directory from accepted SQL chunks, then retained alongside the semantic collection. No live Docker collection was altered. A non-secret rollback configuration inventory is in `build/phase2-local-config-before.json`; both files/directories are excluded from Git.

## Implementation and readiness

- The backfill command now supports `--dry-run` (read-only SQL inventory), `--verify-only` (point checks and no embedding requests), and normal resumable backfill. It enumerates actual active document scopes against the configured demo registry, including empty permitted scopes, cross-checks accepted chunk membership, and compares the before/after corpus inventory and digest. It refuses an unrecognized active scope, missing persistent database, or missing verification directory. Failure reports include verified and remaining points where the vector store is available. All output uses counts and fingerprints, with no model keys, raw record contents or vectors.
- Hosted readiness is conservatively derived from actual accepted scoped chunk IDs and Qdrant point payloads rather than introducing a database migration or treating the old document payload marker as proof. Each hosted point records model identity, payload/projection version, canonical document version, projection digest, and a unique write revision. The verifier checks exact scoped IDs, payload fields, schema and current corpus; writes are checked against current records before the document operation returns success. Old SQLite databases remain compatible. A stale or incorrectly tagged point is repaired rather than counted as ready. The legacy marker remains reserved for the legacy index.
- The cache key includes the verified point-revision digest. A scoped completeness check occurs before cached vector results are accepted, and the verifier checks the current revision again afterwards. Missing or changed points cannot be served as a successful cached result; a repair changes the namespace. Current SQL filtering and hydration remain authoritative. Dated and undated hosted queries reject incomplete scopes before calling the embedding provider.
- Backfill reuses identical approved projections within the current tenant/entity scope, without combining points or source identities. The exact stable chunk UUID is still used for each Qdrant point. Provider failures leave completed points durable; subsequent runs verify and skip them. Ingestion retry uses the same configured embedder and retains already committed attendance rows. The local Qdrant directory lock requires stopping an existing local API before an offline backfill; the live hosted run used a separate local process with the selected directory and no Docker cutover.
- Health reports readiness by verifying the configured demo scopes when the hosted collection schema is compatible, without making model calls. The assessment's authorization checks still occur before retrieval, and only the minimized synthetic projection is sent to OpenRouter. Public health exposes readiness rather than per-tenant counts.

## Actual migration results

| Collection | Dimensions | Distance | Verified points |
|---|---:|---|---:|
| `attendance_chunks` | 32 | cosine | 241 |
| `attendance_semantic_26cf0afb74a44110102153b0103679bdc820856b37df50e049010a21ef59ffb6` | 4096 | cosine | 241 |

The first hosted backfill wrote 231 Tenant A points and 10 Tenant B points, with 38 actual OpenRouter requests and 1,148 input tokens. No top-up was made. At the advertised $0.01 per million input tokens, that is approximately $0.00001148 of embedding usage before any provider billing minimums or credits. All 241 accepted chunk IDs matched both collections exactly, with finite nonzero vectors of the expected dimensions. No unaccepted chunks were indexed. A fresh process reopened the persistent directory and verified all scoped point payloads. A repeat real backfill skipped all 241 existing points and reported **zero provider calls and zero input tokens**.

The original before/after hosted inventory digest was `2ff6323e31800f7f66e84de6f4732e7012f04` (prefix shown). A subsequent verification used an enhanced digest that includes active document IDs/versions, and had the same scope counts. The integrity check of the local database returned `ok`. Before test-query audit events were added, every stored row in documents (7), attendance records (243), chunks (243), feedback versions (1) and query audit events (111) matched the backup. Only legacy indexing markers could be updated as part of rebuilding the rollback collection.

## Live local API checks

The configured local API was opened with the persistent hosted index, with generation still disabled. Its health reported `openrouter`, 4096 dimensions and `ready`.

| Request | Result | Request ID |
|---|---|---|
| Arun check-in evidence, 12 March 2026 | Answered, one citation | `611c01a1-2b4f-4b0d-8131-754ef101a1b7` |
| Repeat same query | Answered, one citation, cache reused | `b2d743c9-1415-4050-abca-badccbaaa38a` |
| Tenant B requests Arun evidence | Unavailable, zero citations | `35371625-2924-453f-86c9-c84d2bf89fe0` |
| Arun evidence on date with no records | Unavailable, zero citations | `5881b517-e862-40e0-bff2-a18444333d8c` |

These four requests used just one query embedding call and 25 input tokens. The repeated and unavailable requests added no model calls. Test requests were audited normally and do not change attendance records. Phase 3 remains responsible for broader remote-working/paraphrase relevance; Phase 4 remains responsible for grounded Groq generation.

## Local cutover, verification and rollback

After successful verification, the private local `.env` was updated only for the approved embedding and Qdrant settings. Existing credentials, database configuration, feedback keys and disabled generation were preserved. The selected settings are:

```dotenv
QDRANT_PATH=./build/local_qdrant
QDRANT_URL=
RETRIEVAL_EMBEDDING_PROVIDER=openrouter
RETRIEVAL_EMBEDDING_MODEL=qwen/qwen3-embedding-8b
RETRIEVAL_EMBEDDING_DIMENSION=4096
RETRIEVAL_EMBEDDING_TIMEOUT_SECONDS=15
```

Use commands from the project root with the local virtual environment. The `--dry-run` and `--verify-only` options perform no embedding calls. Stop the local API before opening the embedded directory for offline verification/backfill; the Qdrant client closes on script completion.

```powershell
& .\.venv\Scripts\python.exe -m scripts.backfill_retrieval_index --dry-run
& .\.venv\Scripts\python.exe -m scripts.backfill_retrieval_index --verify-only
& .\.venv\Scripts\python.exe -m scripts.backfill_retrieval_index
```

For rollback, keep `QDRANT_PATH`, stop the local API, select `RETRIEVAL_EMBEDDING_PROVIDER=token_hash`, blank `RETRIEVAL_EMBEDDING_MODEL` and set `RETRIEVAL_EMBEDDING_DIMENSION=32` in the process environment or private `.env`. Run backfill to repair any records added since the baseline, verify the legacy collection, then restart the API. The 32-dimensional collection was reopened and checked against the exact 241 accepted chunk IDs during this phase. Both collections remain available; no deletion or restoration is needed for a normal rollback.

The existing Docker deployment remains running in its own configuration. The local client uses embedded Qdrant, so the Docker server/client compatibility warning recorded in Phase 0 does not apply to this local path. Evaluate remote client/server compatibility separately if Docker adoption is later authorized.

## Assessment tests and sign-off

The focused provider/vector/cache/retrieval suite passed 67 tests after implementation of manifest readiness and repaired-cache invalidation. The regular pytest entry point now selects disposable memory-backed stores and disabled hosted providers before importing the application, even after the local `.env` cutover. The full regression run passed 404 tests. After the additional hosted partial-ingestion regression was added, the final focused vector/cache/configuration suite passed 37 tests. It covers hosted API ingestion failure after two writes, zero-call rejection of the incomplete index, repeat ingestion without duplicate records, verified repair, cache invalidation, scope and persistence. There was one existing Starlette TestClient deprecation warning. A fresh API instance using the actual updated `.env` reported `openrouter`, `ready`, `4096` and zero embedding calls on health.

**Phase 2 status:** complete for local operation. Both collections are persistent and verified, the approved corpus has been migrated, the local configuration has been switched and tests pass. Docker remains deferred; use its separate private environment configuration if operating that existing deployment later. Phase 3 addresses query understanding and relevance before the full interview demo, and Phase 4 enables live grounded answer generation.
