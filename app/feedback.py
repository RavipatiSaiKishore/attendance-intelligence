"""Validate a scoped feedback example and commit its activation."""

import hashlib
import hmac
import json
import re
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

from sqlalchemy import delete, func, select, text, update
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.audit.attestation import FACTS_VERSION, INTENT_VERSION
from app.audit.store import AuditUnavailable
from app.retrieval.evidence import pack_evidence, record_citation
from app.retrieval.contracts import RetrievalResult
from app.retrieval.packing import project, redact_text, safe_citation
from app.stores.metadata.models import (
    FeedbackActivationRow, FeedbackActiveRow, FeedbackIntentAliasRow, FeedbackLifecycleReceiptRow, FeedbackVersionRow,
)

POLICY_VERSION = "evidence-first-v1"
_PRIVATE_RATIONALE = re.compile(
    r"https?://\S+|\b(?:password|api[ _-]?key|secret|token)\s*[:=]\s*\S+"
    r"|(?<!\w)\+?\d(?:[ .()-]*\d){6,}(?!\w)",
    re.IGNORECASE,
)


class FeedbackConflict(RuntimeError):
    pass


class InvalidIdealOutput(RuntimeError):
    pass


class FeedbackStorageUnavailable(RuntimeError):
    pass


class FeedbackExampleNotFound(RuntimeError):
    pass


class FeedbackReferenceExpired(RuntimeError):
    pass


def fingerprint(value) -> str:
    canonical = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False)
    return hashlib.sha256(canonical.encode("ascii")).hexdigest()


def _verified_output(store, session, attestations, terminal, context, original, ideal):
    payload = terminal.payload
    snapshots = payload.get("feedback_evidence", {})
    sources = payload["public_sources"]
    citations = original["citations"]
    signed = snapshots.get("citations", [])
    if (
        snapshots.get("version") != FACTS_VERSION or not citations
        or len(citations) != len(sources) or len(citations) != len(signed)
        or payload["public_source_count"] != len(citations)
    ):
        raise FeedbackConflict("feedback_evidence_unverifiable")
    if any(ideal.get(name) != original[name] for name in ("attended", "expected_days")):
        raise InvalidIdealOutput("feedback_totals_mismatch")

    facts, _ = _current_facts(
        store, session, attestations, context, terminal.effective_entities,
        terminal.request_id, payload["response_attestation"]["key_id"], sources, citations, signed,
    )
    covered: set[int] = set()
    for claim in ideal["claims"]:
        indexes = claim["citation_indexes"]
        values = {field: value for field, value in claim.items() if field != "citation_indexes"}
        if (
            len(set(indexes)) != len(indexes)
            or any(index >= len(facts) or facts[index] != values for index in indexes)
        ):
            raise InvalidIdealOutput("feedback_claim_unsupported")
        covered.update(indexes)
    if covered != set(range(len(facts))):
        raise InvalidIdealOutput("feedback_coverage_incomplete")
    return {
        "layout": ideal["layout"],
        "evidence": [
            {"source": source, "facts": values, "citation": citation}
            for source, values, citation in zip(sources, facts, citations, strict=True)
        ],
        "attended": original["attended"],
        "expected_days": original["expected_days"],
    }


def _current_facts(store, session, attestations, context, entities, request_id, key_id, sources, citations, signed):
    if not sources or len(sources) != len(citations) or len(sources) != len(signed):
        raise FeedbackConflict("feedback_evidence_unverifiable")
    wanted = {source["record_id"] for source in sources}
    if None in wanted:
        raise FeedbackConflict("feedback_evidence_unverifiable")
    days = [citation["attendance_date"] for citation in citations]
    rows = store.scoped_attendance(
        context, entities, (min(days), max(days)),
        record_ids=wanted, transaction=session,
    )
    records = {row.record_id: row for row in rows}
    projected_records = {entry.record_id: project(entry) for entry in pack_evidence(tuple(rows), ())}
    chunk_ids = list(dict.fromkeys(source["chunk_id"] for source in sources if source["chunk_id"] is not None))
    chunks = store.scoped_chunks_by_ids(context, entities, chunk_ids, transaction=session)
    clock_fields = {field for snapshot in signed for field in snapshot["fields"]}
    projected_chunks = {
        entry.chunk_id: project(entry) for entry in pack_evidence((), tuple(chunks), clock_fields=clock_fields)
    }

    facts = []
    guards = []
    for index, (citation, source, snapshot) in enumerate(zip(citations, sources, signed, strict=True)):
        row = records.get(source["record_id"])
        if (
            row is None or row.document_id != source["document_id"] or row.document_version != source["version"]
        ):
            raise FeedbackConflict("feedback_evidence_changed")
        shown = safe_citation(record_citation(row)).model_dump()
        if any(shown[name] != value for name, value in citation.items()):
            raise FeedbackConflict("feedback_evidence_changed")
        chunk_id = source["chunk_id"]
        chunk = projected_chunks.get(chunk_id)
        if chunk_id is not None and (
            chunk is None or chunk.record_id != row.record_id or chunk.document_id != row.document_id
            or chunk.document_version != row.document_version
        ):
            raise FeedbackConflict("feedback_evidence_changed")
        fields = snapshot["fields"]
        values = {name: getattr(chunk, name) for name in fields}
        guard_source = chunk if chunk is not None else projected_records[row.record_id]
        guard = {
            name: getattr(guard_source, name) for name in ("status", "department")
            if getattr(guard_source, name) is not None
        }
        if not attestations.verify_facts(
            key_id, request_id, index, values, guard, snapshot["digest"],
        ):
            raise FeedbackConflict("feedback_evidence_changed")
        facts.append({"employee_id": citation["employee_id"], "attendance_date": citation["attendance_date"], **values})
        guards.append(guard)
    return facts, guards


@dataclass(frozen=True)
class ActiveExample:
    example_id: str
    version: int
    payload: dict


def _example_id(scope, entities, intent) -> str:
    return fingerprint([scope, sorted(entities), intent])


def _intent_lineages(session, ids):
    rows = session.execute(select(
        FeedbackIntentAliasRow.alias_id, FeedbackIntentAliasRow.example_id,
    ).where(FeedbackIntentAliasRow.alias_id.in_(ids)))
    return {alias_id: example_id for alias_id, example_id in rows}


def _lock_lineage(session, example_id):
    return session.scalar(select(FeedbackVersionRow).where(
        FeedbackVersionRow.example_id == example_id, FeedbackVersionRow.version == 1,
    ).with_for_update())


def _in_scope(payload, authorized) -> bool:
    return (
        payload["scope"] == authorized.context.model_dump()
        and set(payload["effective_entities"]).issubset(authorized.entity_ids)
    )


def _citation_sources(result):
    return [
        {"document_id": identity[0], "version": identity[1], "record_id": citation.source_row[0],
         "chunk_id": citation.source_row[1]}
        for citation in result.citations if (identity := citation.source_identity) is not None
    ]


def _unavailable(result: RetrievalResult) -> RetrievalResult:
    return RetrievalResult(
        request=result.request, retrieval_mode=result.retrieval_mode, outcome="unavailable",
        answer="Attendance evidence changed during the request. Please try again.",
        confidence=0, reasons=("corpus_changed",),
    )


def _cell(value) -> str:
    return re.sub(r"[&<>|\\`\[\]():]", lambda match: f"&#{ord(match[0])};", " ".join(str(value).split()))


def _evidence_first(result, facts):
    lines = ["| Employee | Date | Source | Verified fields |", "| --- | --- | --- | --- |"]
    for citation, values in zip(result.citations, facts, strict=True):
        shown = []
        for name, value in values.items():
            if name not in {"employee_id", "attendance_date"}:
                shown.append(f"{name.replace('_', ' ')} {_cell(value)}")
        source = _cell(f"{citation.source_file} {citation.source_page_or_row}")
        lines.append(f"| {_cell(citation.employee_id)} | {_cell(citation.attendance_date)} | {source} | {', '.join(shown)} |")
    return replace(result, answer="Evidence\n\n" + "\n".join(lines) + "\n\n" + result.answer)


def _matches_example(attestations, ideal, original, original_id, result, sources, facts, guards) -> bool:
    attestation = original.get("response_attestation")
    snapshots = original.get("feedback_evidence", {})
    approved = ideal.get("evidence", [])
    original_sources = original.get("public_sources", [])
    signed = snapshots.get("citations", [])
    if (
        not attestations.can_verify(attestation) or snapshots.get("version") != FACTS_VERSION
        or len(sources) != len(approved) or len(approved) != len(signed)
        or [entry["source"] for entry in approved] != original_sources
        or ideal.get("attended") != result.facts.attended or ideal.get("expected_days") != result.facts.expected_days
    ):
        return False
    current = {fingerprint(source): (values, guard) for source, values, guard in zip(sources, facts, guards, strict=True)}
    if len(current) != len(sources) or len({fingerprint(source) for source in original_sources}) != len(sources):
        return False
    for index, (entry, snapshot) in enumerate(zip(approved, signed, strict=True)):
        match = current.get(fingerprint(entry["source"]))
        if match is None:
            return False
        values, guard = match
        requested = {field: values.get(field) for field in snapshot["fields"]}
        if values != entry["facts"] or set(guard) != set(snapshot["guard_fields"]) or not attestations.verify_facts(
            attestation["key_id"], original_id, index, requested,
            {field: guard.get(field) for field in snapshot["guard_fields"]}, snapshot["digest"],
        ):
            return False
    return True


class FeedbackStore:
    def __init__(self, metadata_store):
        self._metadata = metadata_store
        self._engine = metadata_store.engine

    @staticmethod
    def _existing(session, reviewer_key, key, digest, authorized):
        previous = session.scalar(select(FeedbackVersionRow).where(
            FeedbackVersionRow.reviewer_key == reviewer_key, FeedbackVersionRow.idempotency_key == key,
        ))
        if previous is None:
            return None
        if (
            not hmac.compare_digest(previous.submission_digest, digest)
            or not _in_scope(previous.payload, authorized)
        ):
            raise FeedbackConflict("feedback_idempotency_conflict")
        pointer = session.get(FeedbackActiveRow, previous.example_id)
        return {
            "example_id": previous.example_id, "version": previous.version,
            "activation_event_id": previous.payload["activation_event_id"],
            "status": (
                "deactivated" if pointer is None else "active" if pointer.version == previous.version else "superseded"
            ),
            "effective_entities": previous.payload["effective_entities"],
        }

    def lookup(self, reviewer_key, key, digest, authorized):
        try:
            with Session(self._engine) as session:
                return self._existing(session, reviewer_key, key, digest, authorized)
        except SQLAlchemyError:
            raise FeedbackStorageUnavailable() from None

    def example_status(self, example_id, authorized):
        try:
            with Session(self._engine) as session:
                active = session.get(FeedbackActiveRow, example_id)
                version = session.get(FeedbackVersionRow, (example_id, active.version)) if active else session.scalar(
                    select(FeedbackVersionRow).where(FeedbackVersionRow.example_id == example_id)
                    .order_by(FeedbackVersionRow.version.desc()).limit(1)
                )
                if version is None or not _in_scope(version.payload, authorized):
                    raise FeedbackExampleNotFound()
                return {"example_id": example_id, "version": version.version,
                        "status": "active" if active else "deactivated"}
        except SQLAlchemyError:
            raise FeedbackStorageUnavailable() from None

    def active(self, request, intents, *, transaction=None) -> ActiveExample | None:
        scope = request.scope.model_dump()
        entities = sorted(request.effective_entities)
        ids = {_example_id(scope, entities, intent): intent for intent in intents}
        def active_rows(session, lock):
            aliases = _intent_lineages(session, ids)
            modern_ids = {
                lineage for example_id, intent in ids.items() if intent["version"] == INTENT_VERSION
                for lineage in (example_id, aliases.get(example_id, example_id))
            }
            statement = select(FeedbackVersionRow).join(
                FeedbackActiveRow,
                (FeedbackActiveRow.example_id == FeedbackVersionRow.example_id)
                & (FeedbackActiveRow.version == FeedbackVersionRow.version),
            ).where(FeedbackVersionRow.example_id.in_(set(ids) | set(aliases.values())))
            if lock:
                statement = statement.with_for_update(of=FeedbackActiveRow)
            found = list(session.scalars(statement))
            current = [row for row in found if row.example_id in modern_ids]
            if current or not found or not modern_ids:
                return current or found
            # An explicitly deactivated current lineage must not expose a legacy exact match.
            modern_lineage = session.scalar(select(FeedbackVersionRow.example_id).where(
                FeedbackVersionRow.example_id.in_(modern_ids), FeedbackVersionRow.version == 1,
            ).limit(1))
            return [] if modern_lineage is not None else found

        try:
            if transaction is not None:
                matching = active_rows(transaction, True)
            else:
                with Session(self._engine) as session:
                    matching = active_rows(session, False)
        except SQLAlchemyError:
            raise FeedbackStorageUnavailable() from None
        if len(matching) > 1:
            raise FeedbackConflict("ambiguous_example")
        if not matching:
            return None
        row = matching[0]
        payload = row.payload
        if (
            payload.get("scope") != scope or payload.get("effective_entities") != entities
            or payload.get("provenance", {}).get("intent_fingerprint") not in ids.values()
        ):
            raise FeedbackConflict("incompatible_example")
        return ActiveExample(row.example_id, row.version, payload)

    def apply(self, result, attestations, audit, *, refresh, current_revision):
        intents = attestations.intents(result)
        if not intents:
            return result, {"status": "no_answer" if result.outcome != "answered" else "disabled"}
        try:
            example = self.active(result.request, intents)
        except FeedbackStorageUnavailable:
            return result, {"status": "storage_unavailable"}
        except FeedbackConflict as exc:
            return result, {"status": str(exc)}
        if example is None:
            return result, {"status": "no_active_example"}
        payload = example.payload
        ideal = payload.get("ideal_final_output")
        if (
            payload["provenance"].get("training_policy_version") != POLICY_VERSION
            or not isinstance(ideal, dict) or ideal.get("layout") != "evidence_first"
        ):
            return result, {"status": "incompatible_example"}

        revision = current_revision()
        fresh = refresh()
        if fresh.outcome == "unavailable":
            return fresh, {"status": "base_changed"}
        if current_revision() != revision or (
            fresh.document_revision is not None and fresh.document_revision != revision
        ):
            return _unavailable(fresh), {"status": "base_changed"}
        signed = attestations.evidence(result)
        fresh_signed = attestations.evidence(fresh)
        sources = _citation_sources(result)
        if (
            result.citations != fresh.citations or result.facts != fresh.facts or result.reasons != fresh.reasons
            or result.retrieval_mode != fresh.retrieval_mode or result.confidence != fresh.confidence
            or result.structured_answer != fresh.structured_answer
            or signed != fresh_signed
        ):
            return fresh, {"status": "base_changed"}
        if not signed["citations"] or len(sources) != len(fresh.citations):
            return fresh, {"status": "incompatible_evidence"}

        try:
            original = audit.read(payload["query_request_id"], result.request.scope, result.request.effective_entities)
            original = original[-1].payload if original and original[-1].event_type == "terminal" else {}
            with Session(self._engine) as session:
                if self._engine.dialect.name == "sqlite":
                    session.execute(text("BEGIN"))
                facts, guards = _current_facts(
                    self._metadata, session, attestations, result.request.scope, result.request.effective_entities,
                    result.request.request_id, attestations.active_key, sources,
                    [citation.model_dump() for citation in result.citations], signed["citations"],
                )
                if not _matches_example(attestations, ideal, original, payload["query_request_id"], result, sources, facts, guards):
                    return result, {"status": "example_evidence_changed"}
                if self.active(result.request, intents, transaction=session) != example:
                    return result, {"status": "active_version_changed"}
                customized = _evidence_first(result, facts)
        except (SQLAlchemyError, FeedbackStorageUnavailable, AuditUnavailable):
            return result, {"status": "storage_unavailable"}
        except FeedbackConflict as exc:
            if str(exc) in {"ambiguous_example", "incompatible_example"}:
                return result, {"status": "active_version_changed"}
            return _unavailable(fresh), {"status": "base_changed"}
        return customized, {"status": "applied", "example_id": example.example_id, "version": example.version}

    def activate(
        self, *, authorized, reviewer_key, key, digest, terminal, attestations, original, ideal, feedback, expected_version,
    ):
        scope = authorized.context.model_dump()
        intent = terminal.payload["intent_fingerprint"]
        example_id = _example_id(scope, terminal.effective_entities, intent)
        aliases = {
            _example_id(scope, terminal.effective_entities, candidate): candidate
            for candidate in (intent, *terminal.payload.get("intent_aliases", ()))
            if candidate["version"] == intent["version"]
        }
        event_id = str(uuid4())
        try:
            with Session(self._engine) as session, session.begin():
                if self._engine.dialect.name == "sqlite":
                    session.execute(text("BEGIN IMMEDIATE"))
                matching = self._existing(session, reviewer_key, key, digest, authorized)
                if matching is not None:
                    return matching
                mappings = _intent_lineages(session, aliases)
                lineages = list(session.scalars(select(FeedbackVersionRow.example_id).where(
                    FeedbackVersionRow.example_id.in_(set(aliases) | set(mappings.values())), FeedbackVersionRow.version == 1,
                )))
                if len(lineages) > 1:
                    raise FeedbackConflict("feedback_version_conflict")
                if lineages:
                    example_id = lineages[0]
                    lineage = _lock_lineage(session, example_id)
                    if (
                        lineage is None or not _in_scope(lineage.payload, authorized)
                        or tuple(lineage.payload["effective_entities"]) != terminal.effective_entities
                    ):
                        raise FeedbackConflict("feedback_version_conflict")
                    mappings = _intent_lineages(session, aliases)
                    if any(lineage != example_id for lineage in mappings.values()):
                        raise FeedbackConflict("feedback_version_conflict")
                pointer = session.get(FeedbackActiveRow, example_id)
                if (pointer.version if pointer else 0) != expected_version:
                    raise FeedbackConflict("feedback_version_conflict")
                last_version = session.scalar(select(func.max(FeedbackVersionRow.version)).where(
                    FeedbackVersionRow.example_id == example_id,
                ))
                version = (last_version or 0) + 1
                if version > 2147483647:
                    raise FeedbackConflict("feedback_version_limit")
                verified = _verified_output(
                    self._metadata, session, attestations, terminal, authorized.context, original, ideal,
                )
                now = datetime.now(UTC)
                if terminal.occurred_at < now - timedelta(seconds=attestations.max_age_seconds):
                    raise FeedbackReferenceExpired()
                if expected_version == 0:
                    session.add(FeedbackActiveRow(example_id=example_id, version=version))
                else:
                    changed = session.execute(update(FeedbackActiveRow).where(
                        FeedbackActiveRow.example_id == example_id, FeedbackActiveRow.version == expected_version,
                    ).values(version=version))
                    if changed.rowcount != 1:
                        raise FeedbackConflict("feedback_version_conflict")
                provenance = {
                    name: terminal.payload.get(name) for name in (
                        "provider_attempts", "prompt_version", "retrieval_version", "validation_version", "rendering",
                    )
                }
                provenance.update({"intent_fingerprint": intent, "training_policy_version": POLICY_VERSION})
                event = {
                    "scope": scope, "effective_entities": list(terminal.effective_entities),
                    "reviewer_id": authorized.feedback_reviewer_id, "reviewer_key_id": authorized.key_id,
                    "query_request_id": terminal.request_id, "query_response_id": terminal.request_id,
                    "activation_request_id": authorized.request_id, "decision": "activated",
                }
                session.add(FeedbackVersionRow(
                    example_id=example_id, version=version, reviewer_key=reviewer_key, idempotency_key=key,
                    submission_digest=digest, occurred_at=now, payload={
                        **event, "activation_event_id": event_id, "provenance": provenance, "ideal_final_output": verified,
                        "feedback": _PRIVATE_RATIONALE.sub("[redacted]", redact_text(feedback)).strip(),
                    },
                ))
                session.add(FeedbackActivationRow(
                    id=event_id, example_id=example_id, version=version, occurred_at=now,
                    payload={**event, "training_policy_version": POLICY_VERSION},
                ))
                session.add_all(
                    FeedbackIntentAliasRow(alias_id=alias_id, example_id=example_id)
                    for alias_id in aliases if alias_id not in mappings
                )
        except (IntegrityError, FeedbackConflict) as exc:
            existing = self.lookup(reviewer_key, key, digest, authorized)
            if existing is not None:
                return existing
            if isinstance(exc, FeedbackConflict):
                raise
            with Session(self._engine) as session:
                try:
                    mappings = _intent_lineages(session, aliases)
                    current = list(session.scalars(select(FeedbackActiveRow).where(
                        FeedbackActiveRow.example_id.in_({example_id, *mappings.values()}),
                    )))
                    if any(pointer.version != expected_version or pointer.example_id != example_id for pointer in current):
                        raise FeedbackConflict("feedback_version_conflict") from None
                except SQLAlchemyError:
                    raise FeedbackStorageUnavailable() from None
            raise FeedbackStorageUnavailable() from None
        except SQLAlchemyError:
            raise FeedbackStorageUnavailable() from None
        return {
            "example_id": example_id, "version": version, "activation_event_id": event_id,
            "status": "active", "effective_entities": list(terminal.effective_entities),
        }

    def change_status(
        self, *, authorized, reviewer_key, key, digest, example_id, expected_version, target_version,
        audit, attestations,
    ):
        try:
            with Session(self._engine) as session, session.begin():
                if self._engine.dialect.name == "sqlite":
                    session.execute(text("BEGIN IMMEDIATE"))
                lineage = _lock_lineage(session, example_id)
                if lineage is None or not _in_scope(lineage.payload, authorized):
                    raise FeedbackExampleNotFound()
                receipt = self._lifecycle_receipt(session, reviewer_key, key, digest, authorized)
                if receipt is not None:
                    return receipt
                pointer = session.get(FeedbackActiveRow, example_id)
                active = pointer.version if pointer else 0
                if active != expected_version or target_version == active:
                    raise FeedbackConflict("feedback_version_conflict")
                selected = session.get(FeedbackVersionRow, (example_id, target_version or active))
                if selected is None or not _in_scope(selected.payload, authorized):
                    raise FeedbackExampleNotFound()
                if target_version is not None:
                    self._validate_rollback(session, selected, authorized.context, audit, attestations)
                if target_version is None:
                    changed = session.execute(delete(FeedbackActiveRow).where(
                        FeedbackActiveRow.example_id == example_id, FeedbackActiveRow.version == active,
                    ))
                elif active:
                    changed = session.execute(update(FeedbackActiveRow).where(
                        FeedbackActiveRow.example_id == example_id, FeedbackActiveRow.version == active,
                    ).values(version=target_version))
                else:
                    session.add(FeedbackActiveRow(example_id=example_id, version=target_version))
                    changed = None
                if changed is not None and changed.rowcount != 1:
                    raise FeedbackConflict("feedback_version_conflict")
                now = datetime.now(UTC)
                event = FeedbackActivationRow(
                    id=str(uuid4()), example_id=example_id, version=selected.version, occurred_at=now,
                    payload={
                        "scope": selected.payload["scope"],
                        "effective_entities": selected.payload["effective_entities"],
                        "reviewer_id": authorized.feedback_reviewer_id, "reviewer_key_id": authorized.key_id,
                        "query_request_id": selected.payload["query_request_id"],
                        "request_id": authorized.request_id,
                        "decision": "rolled_back" if target_version is not None else "deactivated",
                        "previous_active_version": active or None, "resulting_active_version": target_version,
                        "training_policy_version": selected.payload["provenance"]["training_policy_version"],
                    },
                )
                session.add(event)
                session.flush()
                session.add(FeedbackLifecycleReceiptRow(
                    reviewer_key=reviewer_key, idempotency_key=key, submission_digest=digest,
                    event_id=event.id, occurred_at=now,
                ))
                response = self._lifecycle_response(event, target_version)
            return response
        except IntegrityError:
            try:
                with Session(self._engine) as session:
                    receipt = self._lifecycle_receipt(session, reviewer_key, key, digest, authorized)
                    if receipt is not None:
                        return receipt
            except SQLAlchemyError:
                raise FeedbackStorageUnavailable() from None
            raise FeedbackStorageUnavailable() from None
        except SQLAlchemyError:
            raise FeedbackStorageUnavailable() from None

    @staticmethod
    def _lifecycle_response(event, active):
        return {
            "example_id": event.example_id, "version": event.version, "governance_event_id": event.id,
            "previous_active_version": event.payload["previous_active_version"], "active_version": active,
            "decision": event.payload["decision"], "effective_entities": event.payload["effective_entities"],
            "query_request_id": event.payload["query_request_id"],
        }

    def _lifecycle_receipt(self, session, reviewer_key, key, digest, authorized):
        receipt = session.get(FeedbackLifecycleReceiptRow, (reviewer_key, key))
        if receipt is None:
            return None
        event = session.get(FeedbackActivationRow, receipt.event_id)
        if event is None:
            raise FeedbackStorageUnavailable()
        if not hmac.compare_digest(receipt.submission_digest, digest) or not _in_scope(event.payload, authorized):
            raise FeedbackConflict("feedback_idempotency_conflict")
        pointer = session.get(FeedbackActiveRow, event.example_id)
        return self._lifecycle_response(event, pointer.version if pointer else None)

    def _validate_rollback(self, session, version, context, audit, attestations):
        payload = version.payload
        ideal = payload["ideal_final_output"]
        intent = payload["provenance"]["intent_fingerprint"]
        if (
            payload["provenance"]["training_policy_version"] != POLICY_VERSION
            or ideal["layout"] != "evidence_first"
            or not attestations.supports_intent(intent)
        ):
            raise FeedbackConflict("feedback_policy_incompatible")
        events = audit.read(payload["query_request_id"], context, payload["effective_entities"], transaction=session)
        terminal = events[-1] if events else None
        if terminal is None or terminal.event_type != "terminal" or tuple(payload["effective_entities"]) != terminal.effective_entities:
            raise FeedbackConflict("feedback_evidence_unverifiable")
        source_payload = terminal.payload
        attestation = source_payload.get("response_attestation")
        snapshot = source_payload.get("feedback_evidence", {})
        sources = [entry["source"] for entry in ideal["evidence"]]
        if (
            not attestations.can_verify(attestation) or snapshot.get("version") != FACTS_VERSION
            or sources != source_payload.get("public_sources")
            or intent not in (source_payload.get("intent_fingerprint"), *source_payload.get("intent_aliases", ()))
        ):
            raise FeedbackConflict("feedback_evidence_unverifiable")
        citations = [
            entry.get("citation") or {name: entry["facts"][name] for name in ("employee_id", "attendance_date")}
            for entry in ideal["evidence"]
        ]
        facts, _ = _current_facts(
            self._metadata, session, attestations, context, terminal.effective_entities,
            terminal.request_id, attestation["key_id"], sources, citations, snapshot.get("citations", ()),
        )
        if facts != [entry["facts"] for entry in ideal["evidence"]]:
            raise FeedbackConflict("feedback_evidence_changed")
