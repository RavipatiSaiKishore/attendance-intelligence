"""Versioned response and intent attestations for scoped feedback."""

import hashlib
import hmac
import json
import re

from app.auth.keys import AuthSettings
from app.domain.models import RequestContext
from app.orchestration.intent import question_tokens, structured_intent
from app.retrieval.contracts import RetrievalResult
from app.retrieval.limits import MAX_PUBLIC_AUDIT_SOURCES
from app.retrieval.packing import project
from app.retrieval.quality import question_requirements
from app.retrieval.rewrite import RewriteFailure, parse_dates, prepare_question

VERSION = "response-v1"
INTENT_VERSION = "intent-v2"
_LEGACY_INTENT_VERSION = "intent-v1"
FACTS_VERSION = "feedback-facts-v2"


class ResponseAttestations:
    def __init__(self, settings: AuthSettings) -> None:
        self.active_key = settings.feedback_attestation_active_key
        self.max_age_seconds = settings.feedback_reference_max_age_seconds
        self._keys = {}
        for key_id, secret in settings.feedback_attestation_keys.items():
            value = secret.get_secret_value()
            if not re.fullmatch(r"[A-Za-z0-9_.-]{1,64}", key_id) or not re.fullmatch(r"[0-9a-fA-F]{64}", value):
                raise ValueError("Invalid feedback attestation key configuration.")
            self._keys[key_id] = bytes.fromhex(value)
        if self.active_key is not None and self.active_key not in self._keys:
            raise ValueError("Feedback attestation active key is missing.")
        if self.active_key is None and (settings.tenant_a_feedback_reviewer_id or settings.tenant_b_feedback_reviewer_id):
            raise ValueError("Feedback reviewer configuration requires an active attestation key.")

    def _digest(self, key_id, purpose, payload):
        message = json.dumps([purpose, payload], sort_keys=True, ensure_ascii=True, allow_nan=False, separators=(",", ":"))
        return hmac.new(self._keys[key_id], message.encode("ascii"), hashlib.sha256).hexdigest()

    @staticmethod
    def _response(response: dict, scope: RequestContext, entities) -> dict:
        return {"response": response, "scope": scope.model_dump(), "entities": sorted(entities)}

    def intents(self, result: RetrievalResult) -> tuple[dict, ...]:
        if self.active_key is None or result.outcome != "answered":
            return ()
        request = result.request
        coverage = result.document_coverage
        scope = {"scope": request.scope.model_dump(), "entities": sorted(request.effective_entities)}
        common = {
            "route": request.route, "final_mode": result.retrieval_mode,
            "entity_filter": request.entity_filter, "date_filter": request.on_date,
            "fields": sorted(coverage.fields) if coverage else [],
            "employees": sorted(coverage.employees) if coverage else [],
            "statuses": sorted(coverage.statuses) if coverage else [],
            "window": coverage.window if coverage else None,
        }
        intent = {**common, "question": request.question}
        if request.route == result.retrieval_mode:
            try:
                prepared = prepare_question(request.question, request.on_date)
            except RewriteFailure:
                prepared = None
            if prepared is not None and prepared.window is not None:
                if request.route == "document" and coverage and coverage.employees:
                    _, _, qualifiers = question_requirements(prepared, coverage.employees)
                    if not qualifiers:
                        intent = common
                elif request.route == "structured":
                    operation = structured_intent(question_tokens(request.question))
                    if operation:
                        _, _, remainder = parse_dates(" ".join(request.question.split()), request.on_date)
                        plain = " ".join(remainder.casefold().strip(" .?").split())
                        supported = {
                            "present_on": {"who was present on", "who were present on", "who is present on"},
                            "average": {"what was the average attendance for", "what is the average attendance for"},
                        }
                        intent = {
                            **common, "operation": operation, "window": prepared.window,
                        }
                        if plain not in supported.get(operation, ()):
                            intent["question"] = request.question
                elif request.route == "hybrid":
                    intent = {
                        **common, "operation": structured_intent(question_tokens(request.question)),
                        "structured_window": prepared.window, "question": request.question,
                    }
        keys = (self.active_key, *(key for key in self._keys if key != self.active_key))
        return tuple(
            {"version": version, "key_id": key, "digest": self._digest(key, version, {**value, **scope})}
            for version, value in (
                (INTENT_VERSION, intent),
                (_LEGACY_INTENT_VERSION, {**common, "question": request.question}),
            )
            for key in keys
        )

    def evidence(self, result: RetrievalResult) -> dict:
        key_id = self.active_key
        request = result.request
        coverage = result.document_coverage
        fields = set(coverage.fields) if coverage else set()
        if coverage and coverage.statuses:
            fields.add("status")
        entries = {
            (entry.document_id, entry.document_version, entry.record_id, entry.chunk_id): entry
            for entry in result.packed_evidence
        }
        record_entries = {
            (entry.document_id, entry.document_version, entry.record_id): project(entry)
            for entry in result.structured_evidence
        }
        evidence = []
        if len(result.citations) <= MAX_PUBLIC_AUDIT_SOURCES:
            for index, citation in enumerate(result.citations):
                origin = (*citation.source_identity, *citation.source_row) if citation.source_identity else None
                entry = entries.get(origin)
                if origin and origin[3] is None:
                    entry = record_entries.get(origin[:3])
                if entry is None or (origin[3] is not None and any(getattr(entry, name) is None for name in fields)):
                    evidence = []
                    break
                values = {name: getattr(entry, name) for name in sorted(fields)} if origin[3] else {}
                guard = {name: getattr(entry, name) for name in ("status", "department") if getattr(entry, name) is not None}
                evidence.append({
                    "fields": list(values),
                    "guard_fields": list(guard),
                    "digest": self._digest(key_id, FACTS_VERSION, [request.request_id, index, values, guard]),
                })
        return {"version": FACTS_VERSION, "citations": evidence}

    def issue(self, response: dict, result: RetrievalResult, *, intents=None, evidence=None) -> dict:
        key_id = self.active_key
        if key_id is None or result.outcome != "answered":
            return {}
        request = result.request
        intents = self.intents(result) if intents is None else intents
        return {
            "response_attestation": {
                "version": VERSION, "key_id": key_id,
                "digest": self._digest(key_id, VERSION, self._response(response, request.scope, request.effective_entities)),
            },
            "intent_fingerprint": intents[0],
            "intent_aliases": list(intents[1:]),
            "feedback_evidence": self.evidence(result) if evidence is None else evidence,
        }

    def verify_facts(self, key_id: str, request_id: str, index: int, values: dict, guard: dict, digest: str) -> bool:
        expected = self._digest(key_id, FACTS_VERSION, [request_id, index, values, guard])
        return hmac.compare_digest(expected, digest)

    def can_verify(self, attestation: object) -> bool:
        return (
            isinstance(attestation, dict)
            and attestation.get("version") == VERSION
            and isinstance(attestation.get("key_id"), str)
            and attestation["key_id"] in self._keys
            and isinstance(attestation.get("digest"), str)
            and re.fullmatch(r"[0-9a-f]{64}", attestation["digest"]) is not None
        )

    def supports_intent(self, intent: dict) -> bool:
        return self.active_key is not None and intent.get("version") in {INTENT_VERSION, _LEGACY_INTENT_VERSION} and (
            intent.get("key_id") in self._keys
        )

    def verify(self, attestation, response, scope, entities) -> bool:
        expected = self._digest(attestation["key_id"], VERSION, self._response(response, scope, entities))
        return hmac.compare_digest(attestation["digest"], expected)
