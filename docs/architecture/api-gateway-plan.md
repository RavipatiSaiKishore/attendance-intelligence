# API gateway plan

The assessment gateway has one job: expose the service and reject a call that fails authentication or request context before any file is parsed and before any attendance row is read. The model does not take part in this decision.

This plan wires that door to the code that already exists.

| Already built | Gateway uses it for |
|---|---|
| `ingest_file` in `app/ingestion/ingest.py` | Upload |
| `answer_question` in `app/orchestration/query.py` | Questions |
| `RequestContext` in `app/domain/models.py` | The caller scope passed into both |
| `GET /health` in `app/main.py` | Liveness, and it stays open |

Feedback, export, vector search, and generation are not part of this build. Their routes, when added, must use the same dependency. They must not grow a second way to identify the caller.

## Rules that do not change between phases

- `/health` is the only route without an API key.
- The key selects the allowed product, tenant, role, entities, and classification. A field in the JSON body or form cannot widen that set.
- A missing key, a wrong key, or a missing scope field returns an error. No parser runs. No SQL read runs.
- Tenant comes from the key's allowed scope. A file, a question, or a `tenant_id` in the body cannot move the call to another tenant.
- Every protected response includes the request id. The audit record for that id is added in a later slice. The id is created here so later logs have something to attach to.
- Local demo keys live in configuration. They are not accounts of real people, and they are not committed as production secrets.

## Phase 1 — Caller identity

**Where:** `app/auth/keys.py`

Define a caller record and a lookup from the raw API key to that record.

| Field | Meaning |
|---|---|
| `key_id` | Public id, safe to log. Never log the raw key. |
| `product_id` | Product this key may call. |
| `tenant_id` | The one tenant this key may read and write. |
| `role` | Role stored on the request context. |
| `entity_ids` | Departments this key may name. |
| `classification` | Highest classification this key may request. |

Seed two local keys:

- Tenant A key. Product `attendance_intelligence`, tenant `tenant_a`, role `hr_admin`, entities `ENT-ENG`, `ENT-FIN`, `ENT-HR`, `ENT-FAC`, `ENT-REC`, classification `internal`.
- Tenant B key. Same product, tenant `tenant_b`, role `hr_admin`, entity `ENT-SALES`, classification `internal`.

Load the raw keys from settings (`TENANT_A_API_KEY`, `TENANT_B_API_KEY`) with obvious local defaults documented in `.env.example`. Compare keys with a constant-time compare.

**Done when:** a known key returns its caller, an unknown key returns none, and tests never print the raw key.

## Phase 2 — Request context

**Where:** `app/auth/context.py`

Build `RequestContext` only after the key has been accepted.

Accepted input, from headers or form fields, not from file contents:

- `X-API-Key`
- `product_id`
- `tenant_id`
- `entity_id`
- `module`
- `role`
- `classification`

Reject, with no further work, when:

- the key is missing or unknown
- any of the six scope fields is missing or blank
- `product_id`, `tenant_id`, `role`, or `classification` does not match the key
- `module` is not `attendance`
- `entity_id` is not in the key's `entity_ids`

The body is not a second source of tenant. If the client sends a tenant, it must equal the key's tenant. A mismatch is a denial, not a reason to switch tenants.

**Done when:** Tenant A's key cannot produce a `RequestContext` for `tenant_b` or for `ENT-SALES`, and a request with no key never constructs a context.

## Phase 3 — Mount the door

**Where:** `app/api/deps.py`, `app/main.py`

- Add a FastAPI dependency, `require_context`, that reads the header and scope fields and returns `RequestContext` or raises `401` / `403`.
- Give every protected route that dependency.
- Leave `GET /health` outside it.
- Create an id per request and return it as `X-Request-ID`.
- Map `IngestError` to `400` with the same request id. Do not include the raw key or file bytes in the error body.
- Keep one process-wide `MetadataStore`. For this slice a SQLite file URL from settings is enough. The default in tests is a fresh memory store on the app fixture.

**Done when:** `/health` answers without a key, and `/query` without a key returns `401` and does not call `answer_question`.

## Phase 4 — Ingest and job status

**Where:** `app/api/routes/ingest.py`

The assessment ingest response is a job, not only a row count. The current parser is synchronous, so the gateway still creates a job and finishes it in the request.

`POST /ingest`

- Multipart file plus the scope fields.
- Dependency supplies `RequestContext`.
- Save the upload under a temp path, call `ingest_file`, then delete the temp file.
- Persist a job row in the metadata store: `job_id`, request id, caller key id, context, checksum, status, record count, error text, stage.
- Status values: `accepted`, `completed`, `unchanged`, `failed`.
- Response: job id, validation result, checksum, status, record count, and failures.

`GET /ingest/{job_id}`

- Same dependency.
- Return the job only when its stored product, tenant, and module match the caller.
- Tenant A asking for Tenant B's job id gets `404`. Do not reveal that the job exists.
- Response: stage, error, normalized record count, completion state.

A second upload of the same bytes by the same tenant completes as `unchanged` and does not increase the stored attendance count. That rule stays inside `ingest_file`. The gateway only reports it.

**Done when:** the engineering CSV uploaded twice with the Tenant A key yields 10 active rows, and the Tenant B key cannot read that job.

## Phase 5 — Query

**Where:** `app/api/routes/query.py`

`POST /query`

- JSON body: `question`, plus the same scope fields.
- Optional `date` and `entity_id` filters. A filter entity must still be one of the key's entities. It narrows the question. It does not grant a new entity.
- Call `answer_question` with the gateway's `RequestContext`.
- Response: answer, citations, confidence, retrieval mode (`structured`), outcome (`answered` or `unavailable`), and the request id.
- Include the tenant, entity, and role that were used. Do not include the API key.

An unavailable question, such as presence on 1 January 2026, is `200` with `outcome: unavailable`. It is not a server error. A failed key check never reaches this branch.

**Done when:** Tenant A's key asking who was present on 12 March 2026 returns `E002`, `E003`, `E005`, and `E006`. Tenant B's key, with both tenants loaded, returns `E101` only.

## Phase 6 — Contract

**Where:** `docs/openapi/openapi.json`, generated from the FastAPI app

- Document `/health`, `/ingest`, `/ingest/{job_id}`, and `/query`.
- Mark the API key as a header security scheme.
- Document `401`, `403`, and `400`.
- Add the example keys and the example questions to the README run section, and label the keys as local demo keys.

**Done when:** a reviewer can read the spec and call the four routes without opening Python files.

## Phase 7 — Tests

**Where:** `tests/security/test_api_gateway.py`

Use FastAPI's test client. Do not start Docker.

| Case | Expected |
|---|---|
| `GET /health` with no key | `200` |
| `POST /query` with no key | `401`, question function not used |
| Unknown key | `401` |
| Tenant A key with body `tenant_id=tenant_b` | `403`, no rows read |
| Tenant A key with `entity_id=ENT-SALES` | `403` |
| Missing `module` | `400` or `403` before ingest |
| Tenant A uploads the engineering CSV twice | second job `unchanged`, 10 rows |
| Tenant B reads Tenant A's job id | `404` |
| Tenant A asks who was present on 12 March 2026 | the four confirmed ids, with citations |
| Tenant B asks the same question after both files are loaded | `E101` only |
| Tenant A asks who was present on 1 January 2026 | `unavailable`, empty citations |
| Error body and logs | no raw API key |

## Later routes, same door

These assessment endpoints are out of this build. When they are added, they take `require_context` and nothing else:

| Endpoint | Blocked on |
|---|---|
| Feedback / training | The correction store does not exist yet. |
| Export JSON, Excel, PDF | The export writers do not exist yet. |
| Health checks for Postgres, Redis, Qdrant, and the model | Those checks are still placeholders. |

## Build order

Implement the phases in order. Do not start Phase 4 until Phase 2 rejects a cross-tenant body. Do not start Phase 5 until an upload through the API is visible to `answer_question` for that same key and invisible to the other key.
