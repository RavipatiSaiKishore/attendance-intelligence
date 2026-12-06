# Scoped feedback and training implementation plan

Follow sections 3.2, 4.2–4.3, 5–7, and 8 of the supplied *AI Assignment Document.docx*. The acceptance flow is an authorized reviewer submitting an ideal output, a versioned improvement appearing on an equivalent query, and isolation and rollback verified through the API.

Use a versioned example store and a deterministic presentation policy. The MVP learns a supported presentation preference, such as putting a cited evidence table before the narrative. The approved example can influence how verified facts are displayed. Authorization, evidence selection, calculations, claim validation, and confidence remain server-owned. The loop works with the provider disabled.

## Phase 1 — Define the API, reviewer access, and query reference

1. Add authenticated `POST /feedback`. Accept a request ID, the original response, explicit feedback text, and a structured `ideal_final_output`. Optionally accept the original question for reviewer context. Reject unknown fields and apply strict byte, count, and nesting limits. Define the ideal output as a supported layout plus structured claims and source references from the original response. Where relevant, include the expected structured totals so validation can verify them against the response. Treat all supplied values as untrusted.
2. Extend the API-key registry with a server-assigned reviewer ID and explicit feedback capability. Keep the target query's role distinct from reviewer identity and capability. Use the gateway's authenticated product, tenant, module, entity grants, role, and classification. Require a reviewer grant for the target scope and the full effective entity set of the original query. Keep existing keys without explicit reviewer grants unauthorized for mutations. Reject caller-supplied reviewer identity or approval state that conflicts with the endpoint contract.
3. Extend the terminal query audit with a versioned, keyed digest of the canonical public response and a server-derived intent fingerprint. Bind the request ID and authorized scope in the digest and include the response fields the reviewer can submit. Build the public response once so its canonical form and the audited digest come from the same object. Store digests and key versions in the audit without storing raw questions or answers there. Use the existing query request ID as the response reference while the API returns one response per request.
4. Bind submissions to an answered terminal event through the scope-checked audit lookup. Verify the original response digest using constant-time comparison and the recorded key version. Use the audited intent, model, provider, prompt, retrieval, and validation metadata. An optional question provides context only. Existing events without the new attestation require the reviewer to rerun the query before submitting feedback. Document the key rotation and replay window, including how long verification keys are retained.

**Exit criteria:** A permitted reviewer can reference the exact response from a completed query. Forged, interrupted, stale, and out-of-scope references cannot create active examples.

## Phase 2 — Validate and activate an example

1. Define one supported improvement for the first release. An evidence-first layout renders the same authorized facts and citations in a server-owned table before the narrative. Validate the ideal output against the attested response and resolve each cited source to current scoped metadata. Verify employee, date, field values, source provenance, and any totals. Require complete coverage. Reject instructions, tool calls, URLs in executable fields, fabricated IDs, extra facts, confidence changes, and unsupported layouts. Never use free-form feedback or submitted answer text as model instructions.
2. Store the verified ideal output in a minimized typed form and persist the feedback rationale subject to field limits, sensitive-data policy, and retention. Keep original response and question bodies transient. Store stable source identifiers, the request and response reference, full scope and effective entities, reviewer identity, UTC time, decision, example version, and model, prompt, retrieval, validation, and training policy versions.
3. Use an immutable version record and a single active pointer per exact scope and intent fingerprint. Commit the new version, pointer update, and activation audit event in one transaction. Require an idempotency key scoped to the reviewer and operation. An identical retry returns the original version and current status, while reuse with a different payload or a competing update from a stale version returns a conflict. Use a database uniqueness constraint and compare-and-swap on the active pointer. Keep database transactions short and independent of provider calls.
4. Return the example ID, version, scope, validation status, activation status, and evidence of activation such as the activation event ID and audit request reference. Return active status only after the transaction commits. A later query's audit event will independently prove application.

**Exit criteria:** Submissions either activate one committed example or leave the prior active state intact.

## Phase 3 — Apply feedback to equivalent queries

1. Define a versioned intent fingerprint from server-owned routing and retrieval metadata. Include route, requested fields or operation, resolved employee IDs, date window, and effective filters. Match only supported, unambiguous intent in the exact authorized product, tenant, module, role, classification, anchor entity, and effective entity set. Record the fingerprint from the server. Never accept a caller-supplied match key. Skip intent matching if normalization would lose a distinction that changes the answer.
2. Look up the active example only after authorization and normal retrieval. Apply it only after the generation service has produced a verified base result. Render the approved layout from the current result and its server-owned citations. Preserve the answer's structured calculations, all required evidence, confidence, and notices. Continue through the existing terminal audit commit before release.
3. Require the recorded example's source dependencies to remain accessible, active, and compatible. Compare the referenced versions and relevant approved facts against current metadata. If the source changes, require reapproval before reuse. Recheck the active version and source eligibility before finalizing a customized result. If either changes during processing, use the verified default if it remains current. Follow the existing refresh or unavailable path if the base answer is stale.
4. Add bounded query audit fields for the applied example ID and version, or a fixed skip reason when the lookup or application fails. Keep example content and feedback text out of retrieval diagnostics, prompts, and ordinary logs. A feedback-store-only outage uses the verified default when its mandatory query audit can still commit.

**Exit criteria:** A materially equivalent, same-scope query displays the approved layout with the same verified facts and records the applied example version. Different scopes and changed evidence cannot reuse the example.

## Phase 4 — Deactivate, roll back, and document operations

1. Add authorized deactivation and rollback operations. Require the expected active version and the same reviewer capability and scope checks used for activation. Append a governance event and change the active pointer atomically. Rollback revalidates the selected historical version against the current scope, policy, and source state before activation. Keep prior versions and their provenance available to authorized operators under the retention policy.
2. Define audited lifecycle codes and redacted error bodies with the gateway request ID. Configure retention for examples, governance events, response attestations, backups, and idempotency records. Keep feedback activation independent from provider availability. Document that a query already finalized before a rollback may carry the prior version in its audit, and that later queries must resolve the new active pointer.
3. Update the README with reviewer provisioning, activation, an equivalent repeat query, deactivation and rollback, and the limitations of this supervised presentation approach. Update and regenerate OpenAPI. Specify status codes and response contracts for the new endpoints.

## Conditional paths

| Condition | Required behavior |
| --- | --- |
| Missing or invalid key | Return the existing gateway authentication error before accessing query audit or feedback data. |
| Valid key without reviewer capability | Return a fixed `403`. |
| Unknown, expired, or out-of-scope request ID | Use the same fixed `404` for these references to avoid disclosing another scope's history. |
| In-scope event is interrupted, unattested, unavailable, or dependency-failed | Reject activation with a fixed `409` and direct the reviewer to a fresh answered query. |
| Malformed or oversized submission | Reject at the request boundary with a documented validation error and omit payload contents from logs and responses. |
| Response digest mismatch, unsupported ideal output, missing or fabricated source, or invalid claim | Reject with a fixed validation or conflict code. Leave the active pointer intact. |
| Source deleted, superseded, reclassified, or no longer approved | Reject activation or skip application. Use normal authorized retrieval and its existing fallback for the live query. |
| Duplicate or concurrent writes, including retries after a lost response | Resolve identical retries idempotently. Return `409` for incompatible retries and stale updates. Keep a single active pointer. |
| Activation, rollback, or governance audit commit fails | Return sanitized retryable `503` with the request ID. Roll back the state change and verify a retry against the original idempotency key. |
| Optional example lookup fails during a query | Serve the independently verified default if the mandatory query audit succeeds. Preserve the existing audit failure `503` otherwise. |
| Ambiguous match, incompatible policy version, absent or deactivated example | Keep the verified default. Record a bounded skip reason where applicable. |
| Unexpected internal error | Use the existing sanitized error path and request correlation. Never report an uncommitted activation or an unaudited successful query. |

## Phase 5 — Verify and sign off

- **Unit tests.** Verify strict schema and size limits, canonical attestations and key rotation, supported intent equivalence and false matches, exact scope binding, claim and citation validation, safe layout rendering, and idempotency conflicts.
- **Integration tests.** Use synthetic attendance data and an isolated database. Record a baseline response, activate an evidence-first ideal output, and repeat with a supported paraphrase. Assert concrete layout improvement, unchanged calculations and confidence, valid citations, the active version in the activation response, and that same version in the repeat query audit. Repeat with the provider disabled. Recreate the app against the same database, deactivate the example, and verify the default layout. Activate a second version and verify authorized rollback to the first.
- **Security tests.** Exercise unauthenticated and non-reviewer mutations, forged response and source references, and denied scope on submission, lookup, application, and rollback. Change product, tenant, module, role, classification, anchor entity, and effective grants independently. Include cross-scope concurrent requests, oversized data, synthetic PII, uploaded instructions, and instruction-like feedback. Check responses, prompts, and logs for leaks.
- **Failure tests.** Exercise concurrent activation and rollback, stale versions, retries after lost acknowledgments, source reclassification, evidence changes during application, missing verification keys, query audit outage, and failed feedback commits. Verify that no failed transaction leaves an active partial version.
- **Completion check.** Run the full suite without Docker using the test provider and temporary stores. Compare checked-in OpenAPI with the live schema. Record the before and after walkthrough, a blocked reuse attempt, and rollback with their request IDs and example version. Sign off when the improvement is visible on the repeat query and independently traceable in the durable audit.
