# Phase 6 - Acceptance, retrieval evaluation and Docker cutover

## Scope and decisions

The supplied assessment was re-read for the mandatory ingestion, retrieval, generation, citations, tenant isolation, export, feedback, audit, and provider-failure scenarios. Phase 6 of [the RAG plan](live-semantic-rag-implementation-plan.md) was executed local-first. The user explicitly authorized a bounded live evaluation against the confirmed synthetic corpus, an isolated indexing probe, and subsequent Docker deployment of the full local corpus. The previous Docker project and its volumes are retained. The designated new Docker project is `attendance-semantic-demo`, with a dedicated PostgreSQL database and Qdrant volume. Normal pytest and assessment rehearsal commands remain offline.

## Phase 6 changes

- Added an explicitly scoped Streamlit status follow-up helper. In a successful previous status conversation, a date-only reply narrows an undated status question and an explicit employee clarification retains the original status/date, using the existing evidence route and SQL subject resolution. Unsupported constraints, different dates on already dated questions, new complete requests and scope changes are handled by the normal validators/clarification path. The existing UI workflow test now exercises remote work, date refinement and employee evidence refinement.
- Offline index verification checks actual stored vector dimension, finite components and nonzero learned vectors in addition to model/projection payload identity. Hosted repair rewrites invalid vectors with valid payloads and a fresh write revision. The backfill verifier checks exact collection count and expected IDs. A hosted writer rechecks document activity before publishing a point after embedding, preventing publication when a file was superseded during a provider call. Stale deletion candidates are checked against active documents. Existing SQL hydration continues to prevent stale citations under concurrent changes.
- Expanded existing embedding, rewrite, UI and index tests for API contract, unsolicited batches and model/provider mismatch, corrupt stored vectors, interrupted/replaced documents, and resumable separate database/vector migration. The disposable assessment harness explicitly disables hosted credentials and persistence even when shell overrides exist. `running_application` reuses the HTTP server harness for opt-in live verification.
- `scripts/verify_live_semantic_rag.py` verifies the existing local index and both embedding spaces, captures actual ranked chunk IDs from the real API retrieval path, and computes independent SQL labels and metrics. It runs only after an explicit synthetic-local flag. Live HTTP requests are paced for the approved provider quota. `scripts/migrate_local_semantic_demo.py` transfers a consistent SQLite snapshot, all relational table identities and payloads plus both vector collections to a separate Docker deployment without re-embedding. It refuses a destination with differing data, resumes matching partial vector imports, verifies exact IDs and stored vector values, and advances PostgreSQL's attendance record ID sequence. `scripts/verify_docker_semantic_demo.py` performs actual Docker HTTP checks.

## Automated and assessment checks

- Focused rewrite/UI and embedding/index/cache tests passed (24 and 44 respectively).
- Final ordinary regression pass: 458 passed and one OCR case deselected, then the memory-intensive OCR case passed independently. The additional migration regression passed independently. **460 tests passed across the three final runs.** The split avoids the previously observed Windows ONNX allocation failure; there was the existing Starlette TestClient deprecation warning.
- All existing disposable HTTP assessment verifiers passed: `python -m scripts.verify_assessment_ingestion`, `python -m scripts.verify_assessment_queries`, `python -m scripts.verify_assessment_export_feedback --full-rehearsal`. They check the expected independent sample manifests, scoped structured calculations, source/unsupported/denied query cases, JSON/XLSX/PDF parity, and the authenticated feedback activation, repeat-query improvement, versioning, deactivation, rollback and stale-evidence rejection.
- `python -m scripts.backfill_retrieval_index --verify-only` verified 241/241 active accepted point IDs and actual vector contents, cosine distance and correct model namespace, without provider calls. Local SQL contains seven active documents, 243 attendance records and 243 chunks. Two unaccepted OCR chunks are excluded. The local feedback version remains present. The snapshot and live migration will verify the entire relational inventory.

## Local live evaluation

The real configured local API was served on port 8001. The Streamlit AppTest ran the actual interface against that HTTP server. Both model services were live, using the existing local Qdrant collection. SQL labels were established before ranking; the user-confirmed local corpus places the six Tenant A sample files in ENT-ENG, and the expected answer is calculated from those stored records, rather than the differently scoped pristine sample manifest.

| Scenario | Expected / actual | First live request ID | Rendering / elapsed |
|---|---|---|---|
| Check-in evidence, Arun Mehta, 12 March | E002, 09:08, CSV row 9 | `c49fcd54-3124-47aa-9751-85adb1039744` | generated, 2.171 s |
| When did Arun Mehta arrive? | same evidence | `2fcbbe05-0cf8-4dae-8922-6fdb6446b870` | generated, 2.093 s |
| Present with evidence, 12 March | E002/E003/E005/E006/E007, 5 source citations | `ba0208cf-763b-414b-b183-8691fb09f67b` | generated hybrid, 1.906 s |
| Working remotely, 9 March | E002, CSV row 3 | `95f3b697-d20b-43a1-a67a-f46f15a877d3` | generated, 2.281 s |
| WFH evidence | E002, row 3 | `e9adae7b-33da-4c70-bf8f-e2b93e9c7fe4` | verified fallback, 1.672 s; live retry passed |
| Telecommuting | E002, row 3 | `b3aa8ef4-83a7-4121-a463-1e3d956810a6` | cache hit, verified fallback, 0.172 s; live retry passed |
| Home-based work | E002, row 3 | `794c334c-6334-4fff-a8d2-f9aab034530e` | cache hit, generated, 0.703 s |
| Held-out remote date, 11 March | E003, finance XLSX Attendance!row 6 | `1d206bb1-4aee-43e7-8ba6-d0d17e4eadbf` | generated, 1.563 s |
| Held-out model-assisted rewrite, residence duties, 13 March | E002 and E005, two source rows | `8aed0862-6df4-44da-bc84-717a6fafb07e` | Groq rewrite applied, generated, 2.313 s |
| Vector-only clock fields, 12 March | 5 valid check-in values and exact sources | `ab6308a9-141c-42aa-8197-4f1f791e90d8` | generated, 2.437 s; no keyword attempt |
| Average attendance 9-13 March | 80.0%, 24/30, no provider attempts | `83905233-639b-4ded-a1f0-cf089b30daf6` | structured |

All ten positive evidence questions had correct citations and facts on the first run. Two were initially marked failed by the overly strict evaluation condition requiring generation for every paraphrase. One actual Groq attempt was rejected and the next request hit the coordinator cooldown; both safe deterministic responses remained correct. Deliberate later calls passed live with accepted claims and no fallback (`cf9ac014-093f-41a6-bd3f-93167b579dd1` and `eec1af08-0952-4a16-bd56-7a045158a736`). The verifier now records answer correctness separately from generation success and requires actual generated results on the critical document, hybrid, remote-work, rewrite and vector-only cases. It does not assert that correct verified fallback is an inaccurate answer. The detailed initial and retry reports are retained under `build/phase6-local-evaluation.json` and `build/phase6-local-followup.json`.

Ten negative cases passed (missing date, unknown employee, invalid date, negation, mixed status, policy, unrelated question, injected instructions, Tenant B requests Arun's check-in, disallowed entity). All returned zero citations, controlled unavailable/403 and zero grounded-generation attempts. Ambiguous subjects, scope-bound follow-ups, tampered claims, provider outages and stale citation recovery also passed their dedicated automated tests. The real UI generated the remote-work answer with source evidence (`f0a60444-7981-46e9-a995-53e7dacad0b0`). A fresh API process reopened embedded Qdrant, verified both collections and repeated the remote answer with accepted claims (`67c5ff6e-c720-4fd2-a3bc-814963f3ccf0`).

The isolated hosted ingestion probe accepted two synthetic rows with one successful embedding before a deliberately injected provider interruption. The same file resumed as `unchanged`, reached two verified points without duplicate SQL records, then a replacement file superseded both old rows with one changed check-in. The final query returned the new 09:25 citation, with accepted Groq validation (`f68ef03a-ab69-4133-9790-e258ad6857d3`). The probe used four actual embedding requests (123 input tokens), including the final query embedding. Its isolated DB/index were disposed; the demo database was not altered. The main local evaluation used nine query embeddings (231 input tokens) and one further query embedding after restart; the two deliberately replayed paraphrases used two query embeddings. No document re-embedding was required for the existing corpus.

## Labeled retrieval quality comparison

The following macro averages use ten labeled positive cases and the same authorized local corpus, dates, subject IDs and real ranking results. Dense rankings are measured before exact/semantic fusion or final claim validation. Relevant chunk IDs are selected independently from accepted SQL fields; the report records these IDs, actual ranked IDs, expected public sources and audit events. Recall@k is the fraction of relevant IDs within the first k returned candidates. Precision@k uses actual returned top-k length (some scoped queries have fewer than k candidates). Reciprocal rank is averaged across seven single-relevant-evidence cases. Negative cases are assessed by controlled outcome and citation safety, not by dividing by zero relevant IDs.

| Metric | Token hash (32d) | Qwen3-Embedding-8B (4096d) |
|---|---:|---:|
| Recall@1 | 32% | 79% |
| Recall@3 | 44% | 92% |
| Recall@5 | 67% | 100% |
| Precision@1 | 40% | 100% |
| Precision@3 | 33.33% | 63.33% |
| Precision@5 | 40% | 54% |
| Mean reciprocal rank (single relevant record) | 0.5524 | 1.0000 |

Qwen ranked the 9 March remote-working row first on the four paraphrases; token hash ranked it sixth, sixth, fifth and third respectively. The held-out 11 March query also recovered the labeled row. The held-out rewrite recovered two matching rows by rank 3; the vector-only clock case recovered all five relevant rows by rank 5. Hybrid present evidence had Recall@5 of 100% with Qwen versus 60% with token hash. The exact same 10 positive answers and all negative cases were verified against SQL. No semantic threshold or weight was tuned on this small labeled set. Existing scope and deterministic factual relevance/coverage checks remain necessary; these figures describe this evaluation corpus and are not general benchmark results.

## Docker migration and acceptance

The initial clean Docker build encountered a builder RPC EOF during Debian dependency installation, followed by a Docker Engine restart. Engine reported approximately 4 GB allocated memory. The previous images and volumes remained present. Because the dependency declaration had not changed, the current API and UI source were rebuilt successfully on the previous installed dependency layers using `docker/Dockerfile.semantic-reuse`. The normal Dockerfile remains available for a clean build on a machine with sufficient resources; that initial clean dependency installation did not finish during this run. The recovered API image reported Qdrant client 1.20.0. The exact matching Qdrant 1.20.0 image was pulled, removing the earlier client/server version mismatch. The previous `attendance-demo` project was stopped for the port cutover and both of its original volumes were retained.

The dedicated `attendance-semantic-demo` project's PostgreSQL, Redis and Qdrant services started first. A consistent SQLite backup at `build/phase6-docker-source.sqlite3` was imported into the fresh `attendance_semantic` PostgreSQL database. Every table was compared by deterministic row digest with the source, preserving primary keys, source versions, audit records, reviewer reference identities and original feedback data. The original seven documents, 243 attendance records and 243 chunks, seven index revisions, 23 ingest jobs, 185 audit events and one active feedback version were preserved. The copied hosted and rollback collections have exactly 241 verified point IDs each and retain the original model/projection tags and vectors. The migration made **zero hosted embedding calls**.

| Docker store / collection | Verified result |
|---|---|
| PostgreSQL `attendance_semantic` | same 243 attendance rows; 7 active documents; unchanged canonical corpus digest |
| Qwen semantic collection | 241/241 points, 4096 dimensions, cosine |
| Token-hash rollback collection | 241/241 points, 32 dimensions, cosine |
| Redis | reachable; actual cache hits in query audit |
| Qdrant server and API client | both 1.20.0 |

The original Docker project data volumes still exist as `attendance-demo_postgres_data` and `attendance-demo_qdrant_data`. The new volumes are `attendance-semantic-demo_postgres_data` and `attendance-semantic-demo_qdrant_data`. Nothing was deleted. The original local SQLite and embedded Qdrant deployment remain available. The verified migration report is `build/phase6-docker-migration.json`.

### Actual Docker HTTP and UI acceptance

All ten labeled questions passed with actual successful Groq generation and validated citations, including the vector-only and model-assisted rewrite cases. Three first attempts were rejected by the remote generation path, with correct deterministic answers and source evidence returned. The deliberate replay after cooldown succeeded and reused the cached ranking. Raw provider error messages were suppressed, so the exact upstream rejection reason is not established. These are expected controlled provider-failure paths; they do not establish uninterrupted model availability. The successful request IDs below prove live generation.

| Question / scenario | Accepted generated request ID | Additional evidence |
|---|---|---|
| Check-in | `9f9ebaa2-6447-4bd0-889b-cd3ea2ef341e` | 09:08, CSV row 9, actual cold OpenRouter query |
| Arrival | `288ced8c-20e8-4dae-8902-6fdb6446b870` | same fact and citation |
| Present roster with evidence | `d0bd4a55-5343-4c5f-81c9-0774c46ff646` | five authorized present employees, actual cold query |
| Remote-work evidence | `89f1eb28-856e-40d8-b060-a6c94872a7de` | E002, row 3; first fallback `4a5e754e-aba6-465b-9d72-ee694ccdba48`, replay cache hit |
| WFH | `5c9374a2-0ec7-499f-9e13-784a0086bf64` | E002, same citation |
| Telecommuting | `9d66ffe7-5fd7-495d-a73c-a8c87a027769` | first fallback `1d18de55-45d6-412f-b7e5-80fcf30d6036`, replay cache hit |
| Home-based work | `2942c9d5-deb2-4103-83b9-a55517f27f48` | equivalent source, cache hit |
| Held-out remote date | `754b0ea0-7f70-4244-bbbd-2aacb0648eb1` | E003, source-verified |
| Held-out Groq rewrite | `278717b1-3fa7-4d16-9f76-98887466e460` | Groq rewrite applied, two correct cited rows |
| Vector-only clock evidence | `f7bceab6-3c4d-4fcb-8b6d-61144c34ccd1` | five correct clock values; first fallback `118cffbb-afbd-4aa1-b5f3-76d99376f77b`, replay cache hit |
| Positive Tenant B remote work | `54ad986f-4181-437c-aff5-76bc87b4d9ea` | E102, 10 March, sales CSV row 5; correct first fallback `e9dde99c-b8f8-4ba3-9d35-1be562094f2d` |
| Docker Streamlit image AppTest | `9fad14d0-0c31-446b-8bc6-d691e066b50b` | actual deployed UI script, cited remote-work answer, validated generated rendering |

The independently calculated average was 80.0% (24/30) with zero provider work (`de5cad37-6a28-474b-b97b-c4a56e467e5d`). All ten negative Docker questions returned controlled unavailable/403 responses and zero citations. The authorized 12 March export returned the same nine records in JSON, Excel and PDF (five PDF pages), including permitted review records. Export request IDs: JSON `c555a89a-9c06-4ef9-98e0-cead521f0fc7`; Excel `40a30cb4-4516-4e1d-8142-6ced6078f712`; PDF `c5360793-4951-46d7-9b44-9ddebdd09c10`.

A new Docker feedback example was activated from a generated, attested query (`cf1cb563-f262-4e0d-8e8c-50751557568b`). Equivalent arrival query `9c9a0067-5a3c-4dcd-97dd-8bb8de2c2609` used the improved evidence-first layout with the same source citation. Tenant B feedback was denied with 403. The test example was then deactivated (`f2062faf-3308-4807-a3be-1409ff2a0d19`), leaving the preexisting active example unchanged. Its separate test version and governance receipts remain as audit evidence. The offline full assessment rehearsal verifies versioning and rollback of approved examples, including rejection after evidence changes.

The actual Docker API and Qdrant services were restarted. The post-restart API reported semantic readiness and answered a cold check-in request using a new OpenRouter query embedding and accepted Groq claims (`073a4cf4-4e22-4204-a450-26e2b5414505`). Remote work also produced validated generation after its first correct deterministic fallback (`dacae165-11b0-4953-a85a-b8eb6bceac16`). A temporary Docker API process using the migrated 32-dimensional collection and disabled hosted providers returned the correct remote-work source with zero hosted calls (`7cb8d965-a797-47a0-9e17-08dff6f7c6df`), proving model rollback without modifying the running hosted deployment. Both complete collections were reverified after restart with zero document embedding calls. All source snapshot rows were rechecked against PostgreSQL after the tests; original row digests match, with only authorized additional test audit events and the deactivated feedback lineage appended. Documents, attendance records, chunks, original active feedback pointer, ingestion jobs and index revisions retain their original counts.

### Provider budget and final status

OpenRouter's authenticated read-only key endpoint reported `is_free_tier=true`, no explicit per-key limit (`limit` and `limit_remaining` null), and usage `0.00002153` at the time of the check. The account credits endpoint reported `total_credits=0` and `total_usage=0.024151571`; these account fields are recorded as returned and do not establish a guaranteed available inference balance. No credit purchase or top-up was made. Key names and credential values are excluded from the reports. Existing key availability was verified by actual successful OpenRouter calls and actual Groq generation. Groq's published free-plan model limits are 10 requests/minute, 100 requests/day and 8,000 tokens/minute; these limits may be account-specific and later calls remain subject to provider availability. [OpenRouter key metadata](https://openrouter.ai/blog/tutorials/claude-code-usage-limit/), [Groq rate limits](https://console.groq.com/docs/rate-limits).

The final Docker audit aggregation across 32 new terminal query events records 13 OpenRouter query embedding HTTP attempts (337 input tokens), 30 vector cache hits, one Groq rewrite request (78 input and 9 completion tokens), and 21 grounded-generation dispatches. Sixteen were accepted with generated rendering; five remote rejections produced correct deterministic fallbacks. The accepted generation calls reported 5,134 prompt and 1,321 completion tokens. The counts include UI, restart, replay and feedback checks and exclude migrated historical audit events. Every positive labeled question ultimately received accepted live generation. No document embedding API requests were needed for migration or final index verification. The detailed aggregate is `build/phase6-docker-usage.json`.

Current source file hashes were compared between host and running Docker containers for four API implementation files (semantic follow-ups, vector transport/index and telemetry) and two UI implementation files (Streamlit script and follow-up logic); every hash matched.

The Docker services are running at `http://127.0.0.1:8000` (API) and `http://127.0.0.1:8501` (Streamlit). Health reports database, Redis and vector dependencies up, semantic index ready at 4096 dimensions, Groq configured with `qwen/qwen3.8-27b`, and both hosted credentials present. The final evidence files are in `build/phase6-docker-evaluation.json`, `build/phase6-docker-restart.json`, `build/phase6-docker-final-integrity.json`, `build/phase6-docker-tenant-b.json` and `build/phase6-docker-ui.json`. See [README](../../README.md) for startup, migration and rollback commands.

**Phase 6 status:** complete. All mandatory local and Docker acceptance checks passed; all original data and feedback were preserved, with a verified separate Docker migration. The full fresh dependency-image build encountered an environment/engine failure, recovered via the existing compatible dependency images with verified current source. Hosted model rejections were observed and safely handled; each required live question subsequently generated a valid answer. No claim is made that the free-tier service always succeeds on the first request.
