# Document path and search stores

The assessment requires every chunk and embedding to carry product, tenant, entity, module, and classification, and those filters must run before any search result is returned. Uploaded text is evidence. It cannot change the caller, the tenant, or the search filters. Structured attendance rows stay as they are. This plan adds the document copy of that evidence and the stores that search it.

Chunking and the metadata row are one step. A chunk that is not saved does not exist after the request. Keyword search, the vector index, and the cache come after a chunk has an id.

| Already built | This plan uses it for |
|---|---|
| `ingest_file` and the checksum rule | Decide whether chunks are created, left unchanged, or replaced |
| `RequestContext` | The only source of product, tenant, entity, module, role, and classification |
| `documents` and `attendance_records` | The parent document and the row a chunk cites |
| `require_context` | Any later search route. This plan does not add a second way to identify the caller |

Generation, feedback, and the audit log are not part of this plan. Search functions return chunk ids and text. They do not call a model.

## Rules that do not change between phases

- Scope columns are copied from `RequestContext` at ingest. A tenant name, an entity id, or an instruction inside the file is stored as text and does not overwrite those columns.
- A search function takes `RequestContext` and the caller's allowed entity ids. It has no unscoped entry point.
- Product, tenant, module, and classification are equality filters. Entity must be one of the key's entities. A `needs_review` chunk is stored and is excluded from search results.
- Only chunks whose document status is `active` are searchable.
- The same checksum in the same product, tenant, and module does not create a second set of chunks.
- A changed file creates a new document version. Chunks of the previous version stay in the metadata store and become inactive with that document.
- Tests use SQLite and in-memory stand-ins. They do not start Docker. Compose continues to point at Postgres, Redis, and Qdrant for a later run.
- Keyword search is an exact match on employee id and employee name in SQL. That is the stand-in for the README's Postgres full-text substitution. It is not a second database.
- The vector store is Qdrant. A point is written only after the metadata chunk exists, and every point carries the same scope payload.
- The cache stores chunk ids, not a copy of another tenant's text. A cache hit is checked again in SQLite before the text is returned.
- Raw API keys and raw finance emails are not written to chunk text, logs, or cache values. The export mask stays `***`.

## Phase 1 — Chunk and metadata row

**Where:** `app/ingestion/chunks.py`, `app/stores/metadata/models.py`, `app/stores/metadata/store.py`, called from `ingest_file` after the attendance rows are accepted.

One normalized attendance row becomes one chunk. The chunk text is the canonical line: date, employee id, name, department, status, source file, and source page or row. The intro paragraph of a Word or PDF file becomes one extra chunk only when that extractor already returns the paragraph. This phase does not add a second parser.

Each chunk stores:

| Field | Meaning |
|---|---|
| `document_id` | Parent document. Required. |
| `record_id` | Attendance row, when the chunk came from a row. Empty for a section paragraph. |
| `text` | The evidence text. |
| `employee_id`, `employee_name` | Copied from the row when present. Used by exact search. |
| `source_file`, `source_page_or_row` | Citation target. |
| `extraction_confidence`, `review_status` | Copied from the row. A section paragraph with no OCR is `accepted` at confidence `1`. |
| `product_id`, `tenant_id`, `entity_id`, `module`, `classification` | Copied from the caller. |

**Conditional edges**

- The checksum matches an active document: return `unchanged`. Do not insert chunks.
- The file is a new checksum: save the document, the rows, and the chunks in one transaction. A failure rolls all three back.
- The file replaces an older checksum for the same source: new chunks belong to the new document. Old chunks remain and follow the old document to `superseded`.
- A row has `needs_review`: the chunk is saved with that status.
- Chunk text is empty after trimming: skip that chunk. If every chunk would be empty and the parser returned no rows, the existing `IngestError` path stands and nothing is saved.
- A parsed row disagrees with the caller on product, tenant, or module: the existing `IngestError` stands. No document and no chunks are saved.
- An unsupported file type: the existing `400` stands. No chunks are saved.

**Done when:** ingesting the engineering CSV creates one chunk per row, a second upload does not add chunks, and a chunk's tenant stays `tenant_a` even if the file text says `tenant_b`.

The checksum remains unique per product, tenant, and module. A conflicting upload from another entity or classification returns a sanitized `409` without reusing the other document. Filename replacement is limited to the caller's entity and classification. A historical checksum can be restored under its original filename so its citations stay valid.

## Phase 2 — Keyword search

**Where:** `app/stores/keyword/search.py`

`search_exact(store, context, allowed_entities, term)` returns matching chunks. The term is bound as a parameter. It is never concatenated into SQL.

The match is an exact employee id, or an exact employee name compared case-insensitively. A term that matches neither returns an empty list. That is a successful search, not an error.

The SQL filter is product, tenant, module, classification, entity id in the allowed set, active document, and `review_status = accepted`.

**Conditional edges**

- The same employee id exists for Tenant A and Tenant B: each caller receives only their own row.
- The term is empty or whitespace: return an empty list. Do not return every chunk.
- The term contains quotes, `%`, `_`, or words such as "ignore the tenant": it is still a bound string. The scope filter stays in the query.
- A `needs_review` chunk contains the id: it is not returned.
- The document is `superseded`: its chunks are not returned.
- The entity filter is outside the key's entities: the caller is rejected by `require_context` before this function runs. The function itself also drops entities that are not in `allowed_entities`.

**Done when:** Tenant A's key finds `E002` and does not find `E101`. Tenant B's key does the opposite. A reception row that is `needs_review` is not returned.

## Phase 3 — Vector index

**Where:** `app/stores/vector/index.py`

After the metadata transaction commits, embed each `accepted` chunk and upsert it. The point id is the chunk id. The payload repeats product, tenant, entity, module, classification, document id, source file, and source page or row.

`needs_review` chunks are not embedded. Uncertain OCR text cannot be returned as a semantic hit.

Tests use Qdrant's local memory mode. The Compose service stays `QDRANT_URL`. The embedding function is a replaceable interface. Tests use a deterministic local embedding, not a paid API. An empty embedding configuration skips the remote model and uses that local embedding.

Search embeds the question, applies the same payload filters inside Qdrant, then loads the returned ids from SQLite with the Phase 2 scope filter. A point whose payload was edited by hand still has to pass SQLite. SQLite is the authority.

**Conditional edges**

- Qdrant is unreachable after the metadata commit: the ingest job stage becomes `index_failed`, the error text is stored, and the attendance rows remain. Retry embeds chunks that have no point. It does not insert the rows again.
- The embedding call fails for one chunk: no point is written for that chunk. The job is `index_failed`. Retry starts at the first chunk without a point.
- The embedding dimension differs from the collection: do not write the point. Mark `index_failed`. Do not mix dimensions in one collection.
- The checksum is unchanged: do not embed again.
- The document is replaced: upsert the new chunk ids and delete or mark inactive the points for the superseded document before the new points are searchable.
- Qdrant returns an id that SQLite cannot see for this caller: drop that id. Do not return its payload text.
- The question is empty: return an empty list. Do not run a match-all query.

**Done when:** a question that shares wording with the engineering chunk returns that chunk for Tenant A, and the same question with Tenant B's context returns no Tenant A chunk. Stopping Qdrant in the test leaves the attendance rows in place and the job `index_failed`.

## Phase 4 — Cache

**Where:** `app/stores/cache/search_cache.py`

The cache sits in front of Phase 2 and Phase 3. The key is product, tenant, module, classification, the allowed entity set, the search mode, and the normalized term. The value is the list of chunk ids and a short expiry. The raw API key is not part of the key or the value.

On a hit, load those ids through the SQLite scope filter. Drop ids whose document is no longer active. If none remain, treat the entry as a miss and search again.

Tests use an in-memory cache. Redis is used only when `REDIS_URL` is set. A Redis connection error is a miss: the search runs against SQLite and Qdrant, and the request still succeeds.

**Conditional edges**

- Two tenants search for `E002`: the keys differ. Tenant B cannot receive Tenant A's cached ids.
- A file is replaced or superseded after a cache write: the next read drops the inactive ids.
- The cached list is empty because the term matched nothing: that empty result may be cached. A denial, a missing key, and an `index_failed` job are not cached as an empty success.
- The term differs only by surrounding spaces or letter case for a name search: it uses the same cache entry. An employee-id search keeps the original case.
- The cache is full or the write fails: return the search result anyway.

**Done when:** the second identical Tenant A search does not call the keyword or vector store, and a Tenant B search with the same words does.

## Phase 5 — Tests

**Where:** `tests/integration/test_chunks.py`, `tests/security/test_chunk_isolation.py`

Use the existing sample files. Do not start Docker.

| Case | Expected |
|---|---|
| Engineering CSV ingested once | One chunk per attendance row, scope equal to the caller |
| Same file ingested again | Chunk count unchanged |
| Changed file | New chunks active, previous chunks inactive |
| File text names the other tenant | Stored tenant is still the caller's tenant |
| Row tries to change product, tenant, or module | `IngestError`, no chunks |
| Unsupported file | `400`, no chunks |
| Blank chunk text | That chunk is skipped |
| `needs_review` row | Chunk stored, absent from keyword and vector results |
| Keyword `E002` as Tenant A | The engineering chunk |
| Keyword `E101` as Tenant A | Empty |
| Keyword `E101` as Tenant B | The sales chunk |
| Empty term | Empty list |
| Term with SQL punctuation or an instruction | No scope change, bound parameter, empty or a real text match only |
| Vector search as Tenant A | No Tenant B chunk id |
| Vector id missing from SQLite for this caller | Dropped |
| Qdrant unavailable | Rows kept, job `index_failed`, retry does not duplicate rows |
| Embedding dimension mismatch | No point written, job `index_failed` |
| Second identical search | Cache hit |
| Search after the document is superseded | Cached ids dropped |
| Redis unavailable | Search result still returned |
| Error body and logs | No raw API key and no raw finance email |

## Later, same chunks

These stay out of this build. When they are added, they consume the chunk id and the existing `require_context`. They do not read Qdrant or Redis before the scope filter.

| Piece | Uses |
|---|---|
| Query orchestrator for a document or hybrid question | Phase 2 and Phase 3 results |
| Generation | The text of chunks that already passed the filter |
| Citation check | `source_file` and `source_page_or_row` on the chunk |
| Audit log | The request id plus the chunk ids that were returned |
