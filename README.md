# Attendance Intelligence

Local microservice for the attendance assignment. It ingests synthetic attendance evidence, answers scoped questions, exports permitted records, and supports an audited feedback loop.

## Tool choices

The architecture figure is a responsibility diagram. These are the local tools for each box.

| Responsibility | Implementation | Relation to the figure |
|---|---|---|
| API | FastAPI and scoped API keys | Gateway authentication and request scope |
| Records, jobs, feedback, and audit | SQLite locally, PostgreSQL in Compose | SQL metadata store |
| Vectors | Qdrant with optional local Ollama embeddings | Token-hash vectors keep the default demo self-contained |
| Exact / keyword search | Scoped SQL lookups | Exact-search substitute for OpenSearch |
| Cache | In-memory locally, Redis when configured | Search result ID cache |
| Ingest processing | Synchronous job tracking and retry | Failed vector indexing can be retried by re-uploading the same source |
| OCR | RapidOCR with ONNX Runtime | Image OCR and quality scoring |
| Files | Temporary upload storage and canonical evidence in SQL | Local substitute for object storage |
| Models | Optional local Ollama with deterministic fallback | Configurable generation |

PPT extraction is a non-goal. The required inputs are CSV, XLSX, DOCX or text PDF, and a scanned image or PDF.

Exact search uses the same metadata database as attendance records.

## Layout

| Path | Role |
|---|---|
| `app/api`, `app/auth` | Gateway |
| `app/domain` | Attendance record and access scope |
| `app/orchestration` | Structured, document, or hybrid route |
| `app/ingestion` | Extractors, OCR, normalization |
| `app/stores/metadata` | SQLite or PostgreSQL records |
| `app/stores/vector` | Qdrant |
| `app/stores/keyword` | Scoped exact lookup |
| `app/stores/cache` | In-memory or Redis cache |
| `app/retrieval` | Filters before generation |
| `app/generation` | Provider chain and grounded fallback |
| `app/governance` | Injection, grounding, citation, schema, claim, masking, and confidence checks |
| `app/audit` | Request audit log |
| `app/feedback`, `app/export` | Corrections and JSON, Excel, PDF export |
| `sample_data` | Synthetic files and expected results |
| `tests/unit`, `tests/integration`, `tests/security` | Automated scenarios |
| `docs/architecture`, `docs/openapi` | Diagram and exported API spec |

## Run

Start Docker Desktop and run Compose from the project root. For the migrated
Phase 6 deployment, use its private project environment and verified images:

```powershell
docker compose --env-file .env.docker-semantic -p attendance-semantic-demo up -d --no-build
```

For a fresh setup, configure a separate Compose environment (database, Qdrant URL,
empty local Qdrant path and provider settings), select a separate project, then
build its images using the normal Dockerfile. The published ports 8000 and 8501
must be available. The local API and UI can use 8001 and 8502 concurrently.

Open Streamlit at `http://127.0.0.1:8501`. The API listens on `http://127.0.0.1:8000`.
`GET /health` is open and reports database and search table access, ingest
job storage, cache reachability, Qdrant reachability, and provider configuration.
Compose uses PostgreSQL and Qdrant volumes.
Upload the sample files in Streamlit to populate this setup. Compose starts
with a separate database from the local SQLite setup.

Compose reads the selected private environment for settings and API keys. The
template `.env.example` lists available settings. The migrated Docker project
uses `.env.docker-semantic` with the existing approved reviewer configuration;
the local `.env` remains configured for SQLite and embedded Qdrant.

The local demo keys below are not real credentials. The defaults are `local-demo-tenant-a` and `local-demo-tenant-b`. Override them with `TENANT_A_API_KEY` and `TENANT_B_API_KEY`. The OpenAPI file is `docs/openapi/openapi.json`.

To install and run locally on Windows without Compose, use Python 3.12, the version supported by the declared OCR dependency. Run these PowerShell commands from the project root with `python` pointing to Python 3.12.

```powershell
python -m venv .venv
& .\.venv\Scripts\python.exe -m pip install '.[dev]'
$assessmentDb = Join-Path ([IO.Path]::GetTempPath()) ('attendance-local-' + [guid]::NewGuid().ToString('N') + '.sqlite')
$env:ATTENDANCE_DATABASE_URL = 'sqlite:///' + $assessmentDb.Replace('\', '/')
$env:REDIS_URL = ''
$env:QDRANT_URL = ''
$env:GENERATION_PROVIDER = 'disabled'
$env:GENERATION_SECONDARY_PROVIDER = 'disabled'
& .\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Use `python -m scripts.verify_assessment_ingestion` from the project root to run the disposable Phase 1 HTTP rehearsal with the development dependencies installed. The command starts its own local API, uses synthetic samples, and prints the job and request IDs for the run.

See the [Phase 1 ingestion record](docs/architecture/assessment-ingestion-signoff.md) for the verified clean environment, OCR results, and dependency coverage.

Upload the engineering week for Tenant A. The same call with the Tenant B local demo key and `tenant_b` / `ENT-SALES` uploads the sales file.

```bash
curl -X POST http://localhost:8000/ingest -H "X-API-Key: local-demo-tenant-a" -F "file=@sample_data/csv/tenant_a_engineering_week.csv" -F "product_id=attendance_intelligence" -F "tenant_id=tenant_a" -F "entity_id=ENT-ENG" -F "module=attendance" -F "role=hr_admin" -F "classification=internal"
```

Ask who was present. A date with no accepted rows, such as 1 January 2026, returns `outcome: unavailable`. Average, highest-department, and lowest-department questions use the same body with a different `question`.

```bash
curl -X POST http://localhost:8000/query -H "X-API-Key: local-demo-tenant-a" -H "Content-Type: application/json" -d "{\"question\":\"Who was present on 12 March 2026?\",\"product_id\":\"attendance_intelligence\",\"tenant_id\":\"tenant_a\",\"entity_id\":\"ENT-ENG\",\"module\":\"attendance\",\"role\":\"hr_admin\",\"classification\":\"internal\"}"
```

```bash
curl -X POST http://localhost:8000/query -H "X-API-Key: local-demo-tenant-a" -H "Content-Type: application/json" -d "{\"question\":\"What was the average attendance for 9-13 March 2026?\",\"product_id\":\"attendance_intelligence\",\"tenant_id\":\"tenant_a\",\"entity_id\":\"ENT-ENG\",\"module\":\"attendance\",\"role\":\"hr_admin\",\"classification\":\"internal\"}"
```

```bash
curl -X POST http://localhost:8000/query -H "X-API-Key: local-demo-tenant-a" -H "Content-Type: application/json" -d "{\"question\":\"Which department had the highest attendance for 9-13 March 2026?\",\"product_id\":\"attendance_intelligence\",\"tenant_id\":\"tenant_a\",\"entity_id\":\"ENT-ENG\",\"module\":\"attendance\",\"role\":\"hr_admin\",\"classification\":\"internal\"}"
```

Ask for stored source evidence with the same local demo key. The response uses `retrieval_mode: document`.

```bash
curl -X POST http://localhost:8000/query -H "X-API-Key: local-demo-tenant-a" -H "Content-Type: application/json" -d "{\"question\":\"Show the source evidence for Arun Mehta.\",\"product_id\":\"attendance_intelligence\",\"tenant_id\":\"tenant_a\",\"entity_id\":\"ENT-ENG\",\"module\":\"attendance\",\"role\":\"hr_admin\",\"classification\":\"internal\"}"
```

Ask for a structured result and the source in one call. The response uses `retrieval_mode: hybrid` when both legs find evidence.

```bash
curl -X POST http://localhost:8000/query -H "X-API-Key: local-demo-tenant-a" -H "Content-Type: application/json" -d "{\"question\":\"Who was present on 12 March 2026? Show the source evidence.\",\"product_id\":\"attendance_intelligence\",\"tenant_id\":\"tenant_a\",\"entity_id\":\"ENT-ENG\",\"module\":\"attendance\",\"role\":\"hr_admin\",\"classification\":\"internal\"}"
```

The optional `filters` object narrows the query within the API key's scope. `filters.entity_id` must be one of the key's permitted entities, and `filters.date` must be one calendar day. In a hybrid query, the evidence follows the day or range in the question and any narrower date filter.

```bash
curl -X POST http://localhost:8000/query -H "X-API-Key: local-demo-tenant-a" -H "Content-Type: application/json" -d "{\"question\":\"Who was present on 12 March 2026?\",\"product_id\":\"attendance_intelligence\",\"tenant_id\":\"tenant_a\",\"entity_id\":\"ENT-ENG\",\"module\":\"attendance\",\"role\":\"hr_admin\",\"classification\":\"internal\",\"filters\":{\"date\":\"2026-03-12\",\"entity_id\":\"ENT-ENG\"}}"
```

Export the rows the key is allowed to see. `format` is `json`, `xlsx`, or `pdf`. Finance emails are masked. A Tenant B key cannot receive Tenant A's rows. Use `xlsx` or `pdf` in place of `json` for the file download.

PDF exports wrap long values and include an `attendance-records.json` attachment with the same scoped records returned by the JSON format. The PDF uses escape sequences for characters outside its display font. Run `python -m scripts.verify_assessment_export_feedback` in the development environment to reproduce the [export and feedback walkthrough](docs/architecture/assessment-export-feedback-signoff.md).

```bash
curl -X POST http://localhost:8000/export -H "X-API-Key: local-demo-tenant-a" -H "Content-Type: application/json" -d "{\"format\":\"json\",\"product_id\":\"attendance_intelligence\",\"tenant_id\":\"tenant_a\",\"entity_id\":\"ENT-ENG\",\"module\":\"attendance\",\"role\":\"hr_admin\",\"classification\":\"internal\"}"
```

Job status uses the same local demo key and sends the scope fields as headers:

```bash
curl http://localhost:8000/ingest/{job_id} -H "X-API-Key: local-demo-tenant-a" -H "product_id: attendance_intelligence" -H "tenant_id: tenant_a" -H "entity_id: ENT-ENG" -H "module: attendance" -H "role: hr_admin" -H "classification: internal"
```

## Streamlit interface

Install the optional interface dependencies from the project root using the same
Python 3.12 environment as the API.

```powershell
& .\.venv\Scripts\python.exe -m pip install '.[ui]'
& .\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Keep the API running. Open another terminal in the project root and launch the UI.

```powershell
& .\.venv\Scripts\python.exe -m streamlit run scripts/attendance_ui.py --server.address 127.0.0.1
```

Open `http://127.0.0.1:8501`. The UI connects to the local API at
`http://127.0.0.1:8000` by default. Set `ATTENDANCE_UI_API_URL` in the UI
terminal if the API listens elsewhere. The API uses `attendance.db` by
default, so uploads persist across restarts when launched from the project
root with the same database setting.

1. Choose Tenant A or Tenant B in the sidebar, then choose the entity and enter the matching API key.
   For a local demo use `local-demo-tenant-a` or `local-demo-tenant-b` if the
   API keys have their default values.
2. In **Attendance chat**, upload one or more CSV, Excel, Word, PDF, or scan
   files for the selected entity. Each upload shows its processing status and job ID.
3. Ask questions in the chat box. Source evidence appears beneath each answer,
   with confidence and retrieval mode under **Answer details**. Include the
   employee, date or period in a question when needed. The API evaluates each
   question independently.
4. In **Export attendance** on the same screen, pick JSON, Excel, or PDF,
   prepare the export, and download it. Questions and exports are limited to
   the selected entity.
5. On **Feedback**, an authorized reviewer can submit a correction for the last
   cited answer in the current scope, deactivate an example, or restore a
   version. Use the reviewer setup in [Feedback example activation](#feedback-example-activation).
   To retrieve the saved version and status, open **Manage an example**, select
   **Check status**, and enter the example ID.

## Implementation and MVP limits

See the [architecture diagram](docs/architecture/system-architecture.md), [canonical attendance schema](docs/schema/attendance-record.json), and [assessment walkthrough](docs/architecture/assessment-submission-signoff.md) and [final assessment acceptance review](docs/architecture/final-assessment-acceptance.md). The local test setup uses SQLite and in-memory Qdrant and cache. Compose supplies PostgreSQL, Redis, and Qdrant. Ingest runs synchronously and records job state in SQL. The health endpoint reports this as `synchronous`. Vector diagnostics measure Qdrant reachability. Model provider status describes configuration and observed failures.

Structured questions are answered from accepted rows only. Document and hybrid questions use the scoped chunk search behind the cache. Unsupported question text returns unavailable without searching. Present counts, status counts, attendance averages, recorded hour totals, and highest/lowest comparisons are calculated in code. Rankings use the share of expected days attended and return all ties. If a ranking question omits the period, the response asks for a date range. A date with no accepted rows returns unavailable. Unconfirmed scan rows are excluded. Tenant B cannot appear in Tenant A's count.

Ask “How many employees were present on 12 March 2026?” for a cited count of
employees marked present. A confirmed day with no present records returns zero.
Ask “What time did Arun Mehta check in on 12 March 2026?” for the verified time
and its source. The deterministic answer uses the approved clock field even
when the generation provider is disabled or unavailable.

Ingestion reads CSV, Excel, Word, text PDF, and the scanned reception image. Text PDFs support multiple pages, Word supports multiple attendance tables, and each parsed record retains its page or table location. The OCR parser supports the bundled reception register layout. Uncertain fields require review before the row can support a query. Uploaded archives and images have size limits, the raw upload limit is 25 MiB, and one file may contain up to 10,000 normalized records. Invalid, nonfinite or out-of-range daily durations and ambiguous tabular headers are rejected before replacing a file. Ingestion runs synchronously and records job state. Repeating a checksum in its original scope reuses the canonical records, and a changed upload supersedes the previous version. Optional Ollama generation and the assessed feedback presentation policy are described below.

## Attendance conversations

The Streamlit chat collects missing inputs in the selected tenant and entity session. Python applies the same authenticated retrieval and calculation rules to the resolved question. Examples of multi-turn questions include:

| Initial question | Clarifying replies or follow-up |
| --- | --- |
| Who has bad attendance? | Below 90%, then 9-13 March 2026. |
| What was the average attendance? | 9-13 March 2026. |
| When did they arrive? | Arun Mehta, then 12 March 2026. |
| Show check-in evidence for an unresolved employee. | Provide the correct full name or employee ID. |
| What was the average attendance last week? | Supply explicit start and end dates with a year. |
| Show source evidence supporting this answer. | The previous successful question is re-evaluated in the current authorized scope, and its current citations are displayed. |
| What about 12 March 2026? | After a successful dated question, this explicitly changes the date while retaining its operation and subject. |

A vague request such as "Show me attendance in Engineering department" can be refined by selecting the calculation or status and then giving a date, retaining the department. A request with no matching evidence is controlled unavailable. An ambiguous identity asks for a unique employee ID or the appropriate selected entity. Selecting another API key, tenant or entity clears conversation history and pending inputs. Say "start over" to abandon a pending clarification. The API remains stateless across requests; an unavailable response can include an `X-Attendance-Clarification` header identifying the missing or unsupported constraint.

For structured totals, ask "What were the total hours worked for 9-13 March 2026?" or "How many employees worked remotely on 9 March 2026?" Total worked hours sum confirmed attended employee-days, and missing or conflicting attended durations require review. Status counts count distinct employees within the selected scope and dates. The existing absence report groups absent, leave and holiday records and labels those categories explicitly.

Set `GROQ_API_KEY` in the private API environment to enable hosted `qwen/qwen3.8-27b` intent classification with Groq Structured Outputs. The backend sends allowlisted attendance vocabulary with placeholders for other details. An unfamiliar intent suggested by the model prompts the user to clarify. The API authenticates the user before forwarding the projection and audits each classifier attempt and outcome. The local resolver supports the documented follow-up examples when a cloud provider is unavailable.

## Retrieval index upgrades

The default embedder hashes tokens into vectors and approximates word overlap.
The provider settings now accept an explicit `RETRIEVAL_EMBEDDING_PROVIDER`.
The `token_hash` provider uses 32 dimensions. The `ollama` provider uses the
configured model and dimension. Omitting the selector preserves legacy local
model-only configuration. `RETRIEVAL_EMBEDDING_TIMEOUT_SECONDS` defaults to the
vector timeout when omitted.

The [hosted RAG implementation plan](docs/architecture/live-semantic-rag-implementation-plan.md)
and [Phase 0 baseline](docs/architecture/live-semantic-rag-phase-0.md) document the
OpenRouter and Groq configuration. The OpenRouter embedding adapter is available
for the local synthetic demo; [Phase 1 verification](docs/architecture/live-semantic-rag-phase-1.md)
records the live smoke test. Configure `RETRIEVAL_EMBEDDING_PROVIDER=openrouter`,
`RETRIEVAL_EMBEDDING_MODEL=qwen/qwen3-embedding-8b`, `RETRIEVAL_EMBEDDING_DIMENSION=4096`
and `OPENROUTER_API_KEY` in the private local API environment when performing the
Phase 2 backfill. Keep the current provider selected until the new collection
has been verified. The hosted generation adapter is now available.
For a Docker-free local API and Streamlit demonstration, use `QDRANT_PATH` to
select a persistent local Qdrant directory and leave `QDRANT_URL` empty. Stop the
API before an offline backfill opens the same directory. Qdrant in-memory mode
remains the default when neither setting is present.
The verified local Phase 2 migration is documented in the
[Phase 2 report](docs/architecture/live-semantic-rag-phase-2.md). From the project
root, `python -m scripts.backfill_retrieval_index --dry-run` inventories SQL without
model calls and `python -m scripts.backfill_retrieval_index --verify-only` verifies
the selected persistent collection without model calls. Run the command without
an option to resume a partial backfill. Keep the local API stopped while the
offline command owns the embedded Qdrant directory. The normal pytest suite
uses offline provider settings and disposable stores, even when `.env` selects
the hosted demo configuration.

If Docker is still listening on ports 8000 and 8501, the local API and Streamlit
can use separate ports. In two PowerShell terminals from the project root:

```powershell
& .\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8001
```

```powershell
$env:ATTENDANCE_UI_API_URL='http://127.0.0.1:8001'
& .\.venv\Scripts\python.exe -m streamlit run scripts/attendance_ui.py --server.address 127.0.0.1 --server.port 8502
```

Open the local UI at `http://127.0.0.1:8502`. Check `/health` on port 8001 for
the configured embedding provider, dimensions and verified readiness.
The [Phase 3 verification report](docs/architecture/live-semantic-rag-phase-3.md)
records the supported remote-work paraphrases, bounded Groq rewrite, exact status
coverage, and shared semantic query cache. The [Phase 4 verification report](docs/architecture/live-semantic-rag-phase-4.md)
records live Groq grounded generation with validated typed claims and local
citations. For the approved synthetic demo, use `GENERATION_PROVIDER=groq`,
`GENERATION_MODEL=qwen/qwen3.8-27b`, `GENERATION_PROMPT_VERSION=attendance-v2`,
`GENERATION_TIMEOUT_SECONDS=15`, `GENERATION_DEADLINE_SECONDS=20`, and
`GENERATION_SECONDARY_PROVIDER=disabled`. Set `GROQ_API_KEY` privately. Structured
calculations and verified deterministic fallback remain available.
Put provider keys only in the private API
environment. The health endpoint reports provider selection, credential
presence, index schema and last embedding call separately; corpus completeness
is verified during migration.

To enable learned semantic embeddings, run a local-only Ollama instance with
a model such as `nomic-embed-text`, set `RETRIEVAL_EMBEDDING_MODEL=nomic-embed-text`
and `RETRIEVAL_EMBEDDING_DIMENSION=768`, and set `OLLAMA_BASE_URL` to the local
server origin. The adapter uses Ollama's [embedding API](https://docs.ollama.com/api/embed).
Use a distinct model name when changing model weights. Each model and
dimension uses its own Qdrant collection. Re-upload existing files in their
original scope or run the backfill below with the API's embedding settings.
The default Compose demo does not start Ollama.

Document retrieval accepts calendar days and supported inclusive ranges, such as `12 March 2026`, `9-13 March 2026` and `2026-03-09 to 2026-03-13`. Exact employee IDs preserve their case. Exact names are resolved within the permitted entities and dates. Ambiguous names require an employee ID. Question text is limited to 4,096 UTF-8 bytes, with up to eight explicit employee lookups per question.

New uploads store canonical attendance dates in Qdrant. To upgrade an existing persistent index for the configured demo tenants, use the same `ATTENDANCE_DATABASE_URL` and `QDRANT_URL` as the API and run the backfill command.

```bash
python -m scripts.backfill_retrieval_index
```

The command can be run again after interruption. It upgrades active points without reimporting records. Until the required vectors are ready, a dated vector query returns a controlled unavailable result. Scoped exact lookups continue to use SQL.


## Hosted RAG diagnostics and recovery

The [Phase 5 operational report](docs/architecture/live-semantic-rag-phase-5.md)
records the request-local audit contract, provider limits, recovery and rollback.
The existing Groq free-tier key is quota-limited; OpenRouter's selected embedding
route is usage-billed. Use only the approved synthetic assessment corpus and
keep both keys in the private local API environment. See the [Phase 0 provider
verification](docs/architecture/live-semantic-rag-phase-0.md) for provider links.

`QUERY_BUDGET_SECONDS` defaults to 90 seconds, with a reserve for mandatory SQL,
feedback and audit verification. The UI HTTP timeout is 120 seconds. The budget
limits optional provider and search dispatch; mandatory database checks retain
the configured SQL timeout. Independent timeouts and provider gates remain active.

A query terminal event identifies the normalized operation, embedding identity,
collection and version, initial and aggregate retrieval activity, cache hits and
misses, candidate/selected counts, provider attempts, token usage when available,
validation and fallback. The initial retrieval counters exclude later refreshes.
The operational counters include refreshes and retries. Health indicates current
configuration and observed status; use the request ID in the restricted audit
store to establish whether a particular answer used a model. Redis failures
bypass the cache, index/provider failures use verified scoped evidence if available,
and required SQL or audit failures produce a controlled error.

For rollback, set `GENERATION_PROVIDER=disabled` to restore deterministic
rendering independently of embeddings. To remove hosted embedding work, use the
[Phase 2 rollback](docs/architecture/live-semantic-rag-phase-2.md) to select, repair
and verify the separate 32-dimensional collection. Keep the original semantic
collection for a later verified cutover. Stop the local API while the backfill
owns the embedded Qdrant directory. No model downloads are needed in hosted mode.


### Verified Docker semantic deployment

The Phase 6 user-approved Docker cutover uses a separate Compose project,
`attendance-semantic-demo`, with private `.env.docker-semantic` settings,
PostgreSQL database `attendance_semantic` and Qdrant 1.20.0. The prior
`attendance-demo` project and volumes are retained. The local SQLite and
embedded Qdrant demo stay separate. The migration originally copied both
collections by exact point ID, stored vector and payload. The running Docker
deployment now keeps only the 4,096-dimensional Qwen collection. Its 241
point IDs match the accepted PostgreSQL chunks.

For an already migrated deployment, restart the verified Docker images:

```powershell
docker compose --env-file .env.docker-semantic -p attendance-semantic-demo up -d --no-build
```

Docker API/UI use ports 8000/8501. The separate local API/UI may use
8001/8502. For an isolated fresh migration, stop the previous Compose project
before starting the new project's PostgreSQL, Redis and Qdrant services on the
published ports. Run `python -m scripts.migrate_local_semantic_demo` with
`--destination-env .env.docker-semantic`, a new `--snapshot` path under `build/`,
and a `--report` path. The tool requires the approved local persistent semantic
configuration and the dedicated empty or exactly matching destination database.
It verifies table digests, sequences, both model spaces and all scoped IDs.
Keep the local API stopped while the embedded Qdrant directory is opened.
For an already migrated data set, do not recopy the database once new Docker
queries or feedback have been committed.

The normal Dockerfile remains the fresh-build path. On the memory-constrained
local Docker Engine, Phase 6 used `docker/Dockerfile.semantic-reuse` to rebuild
current source on the previously verified, unchanged dependency images. The
Qdrant service image is configurable via `QDRANT_IMAGE`; the private new project
selects `qdrant/qdrant:v1.20.0`. Keep project-specific keys in private env files.
To return to the previous deployment, stop `attendance-semantic-demo` using its
private env file and start `attendance-demo` using `.env.docker-demo`. No volume
removal is required. The new deployment can independently disable Groq.
Switching to token-hash retrieval requires rebuilding its 32-dimensional
collection before serving queries.

See the [Phase 6 acceptance report](docs/architecture/live-semantic-rag-phase-6.md)
for the measured local retrieval evaluation, test results and Docker migration
and verification evidence.


## Evidence ranking and confidence

Document retrieval merges exact keyword and vector hits, keeps citations tied to approved sources, and checks canonical attendance records for material disagreement. Exact employee lookups can still use SQL during a vector outage. For each remaining search term, ranking uses approved employee, department and attendance metadata. Qualification requires all of one or two meaningful terms, or at least two thirds for longer requests. Insufficient term matches, missing required employee coverage, and material conflicts yield an unavailable result. A supported date or explicitly requested attendance field can ground a source request that has no remaining terms.

Confidence is `1.0` for confirmed structured results and complete exact evidence with extraction confidence of at least `0.8`. Grounded evidence with a less direct match, weaker extraction, or an exact-only fallback during a vector outage uses `0.65` and includes an explanation. An unavailable result uses `0`. Hybrid responses use the lower confidence of the two returned portions. Attendance calculations count an employee and date once per entity, preserve supporting citations, and require review if contradictory facts would change the calculation.


## Evidence packs and retrieval failures

The retrieval stage caps candidate searches at 128 vector hits and 32 rows per exact lookup. It packs up to eight source entries within an 8 KiB UTF-8 budget, including public citation metadata. It reserves entries for explicitly requested employees and attendance statuses, and drops optional clock fields before dropping an entry. If required coverage cannot fit, the document portion is unavailable. Structured totals and their full trusted citations still come from the deterministic calculator. A pack that cannot substantiate a structured result is ineligible for generation.

The pack exposes approved attendance fields and request-local citation IDs as JSON data. Citation metadata is kept separately, and only packed document sources can appear in document answers. Raw document prose and finance email are excluded. Names and department labels that look like instructions or fail the display policy are withheld. The internal citation allowlist is enforced by the generation validator.

Use `RETRIEVAL_VECTOR_TIMEOUT_SECONDS`, `RETRIEVAL_REDIS_TIMEOUT_SECONDS`, and `RETRIEVAL_METADATA_TIMEOUT_SECONDS` to configure dependency timeouts. The defaults are 5, 2, and 5 seconds respectively. The metadata setting controls PostgreSQL connection and statement timeouts and SQLite lock waits. Redis errors fall back to scoped search. A metadata outage returns HTTP 503 with the request ID when neither route leg can answer independently.

The `attendance.retrieval` logger emits compact operational events with request scope, stage timings, outcomes, and IDs for packed sources. Keep this logger in a restricted operational sink. It excludes submitted questions, evidence text, credentials, and embeddings.

See the [retrieval sign-off](docs/architecture/retrieval-signoff.md) for the no-Docker test command, sample results, and failure walkthrough.


## Generation provider boundary

An eligible document or hybrid request can call the configured Groq or local Ollama provider. The API accepts only supported typed claims whose citation IDs and values match the approved evidence. It renders validated claims from server-owned facts and preserves the calculator's structured sentence, counts, and citations in hybrid responses.

The provider is disabled by default. For the hosted synthetic demonstration, use the Groq settings above. To exercise the boundary with Ollama, set `GENERATION_PROVIDER` to ollama, set `GENERATION_MODEL` to a model available in your local Ollama instance, and configure `OLLAMA_BASE_URL` with its local HTTP origin. The localhost and loopback origins, `host.docker.internal`, and the ollama service name are accepted. `GENERATION_TIMEOUT_SECONDS` controls the socket timeout during the call. The adapter uses the Ollama generation endpoint with streaming disabled. [Ollama generation API](https://docs.ollama.com/api/generate)

Run the Ollama server in local-only mode using `OLLAMA_NO_CLOUD=1` before enabling provider calls. The adapter rejects model names containing a cloud tag. [Ollama local-only configuration](https://docs.ollama.com/faq#how-do-i-disable-ollamas-cloud-features)

The provider receives only the approved document facts and a small task descriptor. It receives no raw user question, file names, access scope, credentials, or structured totals. A failed or malformed provider response leaves the verified deterministic response available. Groq receives request-local subject aliases, while the application resolves display names and identifiers from validated local evidence. Tests use injected deterministic adapters and mocked transports.


### Provider settings and health

Use `GENERATION_PROMPT_VERSION=attendance-v2` for Groq and `attendance-v1` for the legacy Ollama setup. The versioned system template travels separately from the serialized task and approved evidence. The response remains untrusted until the claim and citation validator runs.

`GENERATION_TIMEOUT_SECONDS` bounds one attempt. `GENERATION_DEADLINE_SECONDS` bounds the full provider path, including any failover. The defaults are 5 and 8 seconds respectively. `GENERATION_MAX_CONCURRENCY` caps active provider work per service process at four by default, and requests skip generation when all slots are occupied. A timed-out attempt retains its slot until it stops. `GENERATION_MAX_OUTPUT_BYTES` caps the UTF-8 response at 8,192 bytes by default.

The secondary is disabled by default and the Groq configuration keeps it disabled. For an Ollama primary, to enable a secondary, set `GENERATION_SECONDARY_PROVIDER` to `ollama`, supply `GENERATION_SECONDARY_BASE_URL` and `GENERATION_SECONDARY_MODEL` for a local-only server, and set `GENERATION_SECONDARY_TIMEOUT_SECONDS` if the default of 5 seconds is unsuitable. Its attempt uses the same approved input and the remaining deadline. Only a transient provider failure or rate limit can trigger failover.

`GET /health` shows configuration and the last observed transport status without calling a provider. The status codes are `not_configured`, `not_checked`, `ready`, `unavailable`, `rate_limited`, and `rejected`. A failed provider moves into cooldown for `GENERATION_COOLDOWN_SECONDS`, which defaults to 10. Health uses fixed display labels for local and injected providers. Groq health displays the configured public model ID. Private endpoints, prompts, credentials and raw provider errors are excluded.


### Validating generated answers

A generated citation ID must come from the current request's document pack. For attendance-field claims, every cited row must support the exact employee, date, and requested values in the claim. The renderer uses the existing public file and row metadata. A malformed response, abstention, unknown ID, mixed-row claim, or incomplete subject coverage uses the verified deterministic answer.

Coverage is checked for each approved combination of entity, employee, date, and requested values. Before each provider dispatch, including failover, the service checks that the selected rows are still accessible and still support the approved facts.

After an eligible provider attempt, the service replays authorized retrieval once to check the result and its fallback against the current source state. Generation is never repeated on that replay. A changed result uses the refreshed deterministic answer, and a repeat change during verification returns unavailable. A required metadata outage uses the existing sanitized 503 response. Generated answers keep the retrieval confidence and its explanation. Groq intent, rewrite and generation share a two-slot process-local concurrency gate and rate-limit cooldown.

### Query audit and recovery

The [grounded generation sign-off](docs/architecture/grounded-generation-signoff.md) records the acceptance cases and local provider walkthrough.

Use a persistent metadata database via `ATTENDANCE_DATABASE_URL` to retain query audit events across service restarts. The internal `query_audit_events` table stores at most one provider start and one terminal decision per request ID. The service commits the start before provider dispatch and commits the terminal event before releasing a successful or unavailable result. Authenticated queries that reach a dependency failure also receive a terminal event when the audit store is reachable.

The audit records UTC timestamps, authorized scope, routing and retrieval decisions, bounded source identifiers, provider attempt statuses and model references, validation and fallback codes, and final confidence and outcome. Configured model names are recorded as SHA-256 references. Public citation source lists that exceed the audit cap include a count and digest. The audit excludes raw questions, prompts, provider responses, source text, credentials, and exception messages.

The API returns `503 query_audit_unavailable` and a request ID if either required audit commit fails, including when a shared metadata outage also prevents auditing. Use the request ID to correlate the response with the redacted operational log. Restrict table access to authorized operators and use the internal scope-checked lookup for application reads. Apply the deployment's retention policy to the audit store and its backups. The service does not automatically purge events.

After draining query workers, run `python -m scripts.recover_query_audit --before <cutoff-with-timezone>` against the same metadata database to preview starts missing a terminal event. Use an ISO 8601 cutoff earlier than any live request. Repeat with `--apply` to append interrupted decisions. Rerunning the command preserves existing terminal decisions.

## Feedback example activation

The [feedback sign-off](docs/architecture/feedback-training-signoff.md) includes the reproducible walkthrough, request IDs, and acceptance coverage.

`POST /feedback` verifies the exact answered `/query` response, checks the ideal output against current authorized evidence, and activates a versioned example. The response includes an example ID, version, validation and activation statuses, effective entities, and an activation event ID.

An equivalent query in the same exact scope can use the active example even when the generation provider is disabled. For example, an approved response to “Show check-in evidence for Arun Mehta on 12 March 2026” also applies to “Find arrival evidence for E002 on 12 March 2026” when both resolve to the same verified evidence. The service prepends an evidence table to the original narrative and preserves the public citations, calculations, confidence, and notices. The terminal query audit records the applied example ID and version or a fixed skip status.

Paraphrase matching covers document queries with resolved employees, explicit dates, and no additional qualifiers, plus supported simple present-on and average questions. Hybrid queries and requests with extra qualifiers use exact question matching. Examples from the earlier intent fingerprint also use exact matching. Approve a fresh query to enable supported paraphrases for an older example. If a cited record changes, a version changes while the query is running, or the example store is unavailable, the service uses the verified default when available. [Feedback implementation plan](docs/architecture/feedback-training-plan.md)

To enable a reviewer, provision a private non-demo tenant API key and set its `TENANT_A_FEEDBACK_REVIEWER_ID` or `TENANT_B_FEEDBACK_REVIEWER_ID` to a stable operator-assigned identifier. Set `FEEDBACK_ATTESTATION_ACTIVE_KEY` to a key version and `FEEDBACK_ATTESTATION_KEYS` to a JSON object mapping versions to independently generated 32-byte hexadecimal secrets. Keep the secrets outside source control and use the same configuration on every worker. Leaving these settings unset keeps feedback reviewer access disabled.

Run a fresh query after enabling attestation or upgrading from reference verification. Submit the six query scope fields, `query_request_id`, the complete query JSON as `original_response`, a feedback rationale, and `ideal_final_output` with layout `evidence_first` and structured claims. Each claim includes an employee ID, an ISO date, zero-based `citation_indexes` into the original response, and any document fields the original query requested. Include any non-null `attended` and `expected_days` totals unchanged. The set of claims must cover every citation. `original_question` is optional reviewer context. Requests are limited to 256 KiB, and activation requires complete audited provenance for every citation, up to 128.

Send a unique `Idempotency-Key` header for each activation. Reuse it with the same payload to recover the committed version and its current status after a lost response. For the first activation, omit `expected_version` or set it to `0`. To replace an active example, send a new idempotency key and the current version in `expected_version`. A stale version or an idempotency key reused with different content returns `409`.

The reference window defaults to 24 hours and is configurable with `FEEDBACK_REFERENCE_MAX_AGE_SECONDS`. During key rotation, deploy the new key alongside the old key to all workers before switching the signing key. While both keys are available, rerun the query and reapprove the example with its current `expected_version`. This preserves the example ID and creates a version verifiable under the new key. Retain the old key for at least the full reference window after its last use, and longer if a historical version still needs to be eligible for rollback. The query audit stores keyed digests and versions. The example store keeps the validated structured output and the bounded rationale with common email, telephone, URL, and labeled secret patterns redacted. Original question and response bodies remain transient. Apply the deployment's retention policy to the example records, activation events, idempotency history, and backups.

### Deactivate or restore an example

Use the same reviewer key and exact six scope fields as activation. Each operation requires an `Idempotency-Key` header. A retry with the same key and body returns the original governance event ID and the current active version.

| Operation | Request fields in addition to scope |
| --- | --- |
| `POST /feedback/{example_id}/deactivate` | `expected_version` is the currently active version. |
| `POST /feedback/{example_id}/rollback` | `expected_version` is the currently active version, or `0` if deactivated. `target_version` selects a prior approved version. |

For example, with version 2 active, deactivate with `expected_version: 2`. Repeat the equivalent query to see the default layout. Roll back with `expected_version: 0` and `target_version: 1`. Repeat the query again and check that the terminal audit records version 1. A query that finished rechecking its example before a lifecycle change committed can carry the previous version even if the response arrives later. Queries started after the commit resolve the updated pointer. New activations always use a higher version, including after rollback or deactivation.

Rollback rechecks the historical version's exact scope, policy compatibility, original attestation, and current source records. Changed or unavailable evidence leaves the active state intact. Authorized database operators can review the immutable version and governance records in `feedback_versions` and `feedback_activation_events`. Use the governance event ID and request ID to correlate lifecycle changes.

Lifecycle errors return a fixed `detail` and the gateway `request_id`. An unknown or inaccessible example or historical version returns `404 feedback_example_not_found`. Stale active versions, an already active target, and idempotency conflicts return `409`. Incompatible policy and changed or unverifiable evidence also return `409`. Malformed fields return `422`. Audit or feedback storage failure returns a retryable `503`.

### Feedback retention

Set the deployment-approved `FEEDBACK_EXAMPLE_RETENTION_DAYS`, `FEEDBACK_GOVERNANCE_RETENTION_DAYS`, `FEEDBACK_ATTESTATION_RETENTION_DAYS`, `FEEDBACK_IDEMPOTENCY_RETENTION_DAYS`, and `FEEDBACK_BACKUP_RETENTION_DAYS` values. Run `python -m scripts.report_feedback_retention` against the initialized metadata database to preview UTC cutoffs and candidate counts. Attestation retention must cover the feedback reference window. Backup expiry is configured in the backup system using the approved cutoff.

Apply retention through the authorized database maintenance process. Keep active lineages and all versions, provenance, and attestations needed for retained history or rollback. Review inactive examples as complete lineages, including whether removing an inactive current example would expose an older exact-match example. Where approved for removal, remove expired lifecycle receipts before their governance events and remove the lineage's `feedback_intent_aliases` before deleting the inactive lineage and its embedded activation receipts. Recheck for example references before removing an expired query attestation, and retain the query's audit events together. Take these maintenance decisions against current state with writers drained or equivalent transactional protection. The report leaves database records intact.
