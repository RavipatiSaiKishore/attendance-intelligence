# Attendance Intelligence architecture

```mermaid
flowchart TD
    Client[Reviewer or API client] --> Gateway[FastAPI gateway and API-key scope]
    Chat[Streamlit scoped clarification] --> Gateway
    Client --> Chat
    Gateway -->|Accepted upload| Ingest[Ingest jobs, parsers and OCR]
    Ingest -->|One transaction| SQL[(Documents, canonical rows and chunks)]
    Ingest -->|Committed accepted chunks| Vector[(Qdrant vector index)]
    Gateway -->|Authorized query| Route[Intent classification and routing]
    Route --> Scope[Apply product, tenant, module, entity, role and classification]
    Scope -->|Structured| SQL
    Scope -->|Document or hybrid| RetrievalAudit[Commit hosted retrieval audit]
    RetrievalAudit --> Rewrite[Bounded local and Groq query interpretation]
    Rewrite --> Search[Scoped exact and vector retrieval]
    Search --> Embed[Minimized OpenRouter Qwen3 query embeddings]
    Embed --> Vector
    Search --> SQL
    Search --> Vector
    Search --> Cache[(Scoped cache of IDs)]
    SQL --> Pack[Calculate or pack approved evidence]
    Search -->|Recheck candidate IDs in SQL| Pack
    Pack -->|Optional approved projection| Start[Commit provider-start audit]
    Start --> Provider[Groq Qwen 3.8 grounded claims or configurable adapter]
    Pack -->|Verified deterministic answer| Answer[Claims, citations, confidence and fallback]
    Provider -->|Untrusted output| Answer
    Gateway -->|Authorized reviewer| Feedback[Attest, validate, activate or roll back]
    Feedback --> SQL
    SQL -->|Current compatible example in the same scope| Answer
    Answer -->|Commit terminal decision| Audit[(Scoped audit events)]
    Audit --> Response[Release query response and clarification hint]
    Gateway -->|Authorized export| Export[Scoped SQL selection and masking]
    SQL --> Export
    Export --> Files[JSON, XLSX and PDF]
```

| Assessment responsibility | Implementation and verification |
| --- | --- |
| Gateway and scope | [API dependencies](../../app/api/deps.py) and [caller context](../../app/auth/context.py) bind the key and validate scope before operations use the stores. |
| Ingestion, OCR, and provenance | [Ingestion](../../app/ingestion/ingest.py) validates and normalizes inputs. [OCR](../../app/ingestion/ocr/scan.py) records confidence and review state. Documents, rows, and evidence chunks commit together. |
| Metadata, exact, vector and cache | [SQLAlchemy metadata](../../app/stores/metadata/store.py) uses SQLite locally and PostgreSQL under Compose. Exact lookup runs in SQL. [Qdrant](../../app/stores/vector/index.py) and the [cache](../../app/stores/cache/search_cache.py) supply candidate IDs which SQL rechecks for scope and current document state. |
| Orchestration and generation | The [chat resolver](../../app/orchestration/chat_intent.py) preserves authorized conversational constraints and requests clarification. The [query route](../../app/api/routes/query.py) invokes the structured, document, or hybrid path. The [generation service](../../app/generation/service.py) sends a bounded approved projection to an optional provider and validates output before rendering. |
| Audit and feedback | [Query audit](../../app/audit/query.py) commits a terminal decision before release. The [feedback store](../../app/feedback.py) uses attested responses, scoped examples, evidence verification, and versioned activation and governance events. |
| Export | [Export selection](../../app/export/records.py) filters rows in SQL and masks sensitive values before building the three output formats. |

The [canonical attendance schema](../schema/attendance-record.json) is exported from the [attendance model](../../app/domain/models.py). The [fixture manifest](../../sample_data/expected/canonical_records.json) provides checksums, ingest scope, and expected records for synthetic data.
