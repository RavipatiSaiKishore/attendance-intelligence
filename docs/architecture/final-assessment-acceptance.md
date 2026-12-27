# Final attendance intelligence acceptance review

## Review scope

Checked sections 3-10 of the supplied AI Assignment Document against the current implementation, existing assessment verifiers, security and retrieval regressions, and the local and Docker demo configurations. The user also required conversational clarification for vague and difficult attendance questions. The supported data is synthetic attendance evidence.

## Findings and implemented corrections

| Area | Findings and correction |
| --- | --- |
| Conversational grounding | Date-only replies, requests for the preceding result's sources, and employee corrections could lose the original operation or constraints. The chat now tracks actionable clarification reasons, replays source follow-ups against current authorized evidence, retains dates and department or employee context, and clears context when the selected authorization changes. |
| Missing context | Daily counts, averages, rankings, and clock queries ask for missing inputs. A pronoun in a direct clock question prompts for the employee, and the next turn can supply the date. An ambiguous or unresolved employee prompts for a unique ID or full name. A recognized calendar expression can be corrected through an explicit replacement date. Ambiguous ranking requests can be refined to employees or departments. |
| Model-assisted intent | An unfamiliar model-suggested attendance intent prompts the user to clarify before executing a newly inferred operation. Intent vocabulary remains minimized, and the gateway resolves authorization independently. |
| Structured arithmetic | Added validated status counts and total recorded worked hours, including zero counts grounded by the confirmed roster, deduplication, incomplete or conflicting duration handling, and date-only API filters. Calculations reject unsupported textual qualifiers, including unrecognized employee constraints. A supported department qualifier narrows the calculation within the authorized scope. |
| Ingestion and provenance | Text PDF extraction now handles multiple pages, and Word extraction handles multiple attendance tables with identifiable table locations. Ambiguous CSV or workbook headers and truncated CSV rows are rejected. Invalid daily hours (including NaN, infinity and out-of-range values) fail validation before replacing records. |
| Upload and OCR safety | File sizes, document archive expansion, worksheet dimensions, record counts and image dimensions are bounded. Portable filename validation prevents device filenames and unsafe path characters. Blocking ingestion runs in a worker thread, the shared OCR engine is serialized, and invalid scanned dates or unrecognized extra-row identifiers require review or a controlled error. Full HTTP rehearsals exposed an ONNX allocation failure. The bounded detector uses the supported register region, avoids detector upscaling, limits inference threads, and preserves low-confidence corrected IDs as unreadable. OCR failures return HTTP 503 with a failed job reference, without committing partial evidence. |
| API contracts and documentation | The query response can carry an optional clarification reason header; its answer and attestation body contract remains compatible. The OpenAPI specification, README and architecture diagram reflect the implemented behavior. |

## Mandatory acceptance checklist (assessment section 7)

| Requirement | Verification |
| --- | --- |
| Mixed-format ingestion | CSV, XLSX, DOCX, text PDF and scanned image fixtures are accepted and normalized. Multi-page PDF and multi-table DOCX regressions check coverage. |
| Extraction traceability | Canonical record/source identifiers are checked against the fixture manifest. Source references retain row, page, line or table location. |
| OCR and handwriting | The real scanned-register regression verifies uncertain handwriting remains unconfirmed and cannot serve as an accepted attendance fact. |
| Idempotency and changed files | Checksum replay, version replacement, restoration, scoped conflict handling, indexing retry, and invalid replacement preservation are tested. |
| Structured answers | Scoped counts, averages, highest/lowest rankings, ties, total hours and status counts are independently checked against canonical facts. Duplicate facts are counted once; material conflicts are unavailable. |
| Evidence answers | Exact, learned vector and hybrid retrieval use authorized accepted evidence. Citation and generated claim validation exercise hallucinated, missing, duplicate, wrong-value, stale and cross-scope cases. |
| Unavailable answers | Unknown dates, employees, unsupported restrictions, incomplete evidence, missing fields and provider outages produce controlled results. Actionable clarification reasons support the chat. |
| Tenant isolation | Tests check product, tenant, module and classification boundaries, SQL aggregates, vector/keyword candidates, feedback, and export. Live negative probes request a different tenant's employee. |
| RBAC and entity isolation | API keys bind allowed role, classification, product, tenant and entities before retrieval. Unauthorized filter overrides and exports are denied; the generator receives only approved evidence. |
| Prompt injection | Uploaded instructions are treated as untrusted source data, and model input uses facts and aliases rather than raw uploaded prose. Attested feedback and claim validators cannot widen access. |
| PII and leakage | Synthetic contact fields are masked during exports and free-text email values are redacted. Hosted query and embedding projections minimize raw identity data. Tests cover source, answer and export leakage. |
| Provider failure | Bounded timeouts, malformed responses, invalid vectors, quota/authentication rejection, dependency outage, audit failure and deterministic fallback are exercised. |
| Feedback-driven learning | The authenticated full rehearsal checks versioned activation, equivalent-query improvement, cross-scope denial, restart, deactivation, rollback and stale-evidence rejection. |
| Export consistency | JSON, XLSX and PDF are independently checked for equivalent permitted records and source references. Spreadsheet string values are emitted as text. |

## Conversational and operational boundary

Conversation state belongs to the Streamlit session. Each submitted or resolved question is authorized independently by the stateless API. The chat prompts for missing context, supports the documented attendance operations, and returns unavailable when evidence is absent or an unsupported restriction cannot be resolved. It requires explicit dates for vague calendar periods. The demo's existing absence category combines absent, leave and holiday records under a clearly labeled nonattendance result. The OCR reader supports the supplied scanned-register layout, and the text PDF parser advises supplying scans as images when a text layer is absent. Production deployment would require the documented stronger credential management, distributed resource controls, and provider availability. The assessment permits these MVP boundaries.


## Final verification results

All **486 distinct automated tests passed**, including the real scanned-register OCR case and a simulated OCR memory failure. The ordinary suite was divided into isolated batches after a Windows resource interruption. The final targeted OCR, security, UI and intent-confirmation reruns passed. A separate temporary-directory permission error was eliminated by using a fresh workspace test directory. No test remains skipped or failing.

| Assessment rehearsal | Final result |
| --- | --- |
| Mixed-format ingestion and job status | Passed after the bounded OCR correction |
| Structured, document and hybrid query scenarios | Passed |
| Export and authenticated feedback full rehearsal | Passed after the bounded OCR correction |
| Installed dependency consistency | Passed, no broken requirements |
| OpenAPI contract and reproducible source archive | Passed |
| Local learned-vector inventory | 241/241 valid points |
| Docker learned-vector inventory | 241/241 valid points |

The existing 32-dimensional baseline collection also retains 241 verified points in each deployment. The local and Docker databases contain identical seven document versions, 243 canonical attendance records, 243 chunks (241 accepted searchable chunks), and active feedback. The final API and Streamlit source hashes match across both deployments.

## Live synthetic evaluation

| Scenario | Result | Request ID |
| --- | --- | --- |
| Local vague clock question, missing employee | Requested a full employee name or ID | `2e1d6bee-2e4e-48e2-a4f1-d9959b2ae4d9` |
| Local reply with employee, missing date | Requested the date | `41d8441f-39da-46ac-b230-c56fbd1aaae5` |
| Local completed clock follow-up | Correct 09:08 and source row 9, safe deterministic rendering after Groq HTTP 400 rejection | `f34fe517-22cb-4af9-86ee-ffeb5bf0f0ca` |
| Local residence-duty paraphrase | Groq rewrite applied, real learned retrieval, verified remote-work citation and accepted Groq generation | `bb3b486c-db41-4d3c-8810-b043e0e82008` |
| Local attempted cross-tenant request | HTTP 403 | `fee8bed4-586b-4efd-ae67-171a1e4848ce` |
| Docker hybrid attendance roster | Five correct sources; verified deterministic fallback after Groq HTTP 400 rejection | `cdaa4971-debc-4d91-ae3d-9158abbd71a9` |
| Docker deliberate hybrid replay | Five correct sources and accepted Groq generation, cached embedding reused | `d9450930-a337-48d0-ae43-63a3e178e657` |
| Docker total worked hours on 12 March | 43.28 hours from confirmed canonical records | `457c37a0-a6ae-4c3c-b55a-dc7fa5f834b2` |
| Docker aggregate and export/security checks | 24 of 30 expected days, zero model generation for calculation, nine permitted rows matched in JSON/XLSX/PDF, tenant isolation and denial passed | See Docker verification report |

The live evaluation used two local OpenRouter query embeddings and one Docker query embedding. The Docker retry used the verified cache and made zero additional embedding calls. No document vectors were regenerated and no credits were purchased. External Groq rejections were recorded with sanitized HTTP status codes. Correct deterministic answers remained available; the explicit repeat demonstrated successful generation in Docker.

Machine-readable local and Docker evidence is in `build/final-local-live.json`, `build/final-docker-live.json` and `build/final-docker-replay.json`. Disposable assessment evidence is in the corresponding `build/final-assessment-*.json` files. The final review is limited to the assessed synthetic MVP, its documented operations, and the tested conversation patterns. Arbitrary business calculations require supported input and sufficient approved attendance evidence.
