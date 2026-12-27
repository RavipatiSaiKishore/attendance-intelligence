"""Classify a question and run the document route. The route does not choose who may see data."""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass, replace
import re
from time import perf_counter
from typing import Literal

from app.domain.models import RequestContext
from app.orchestration.intent import classify_route as classify_route
from app.orchestration.intent import question_tokens, structured_intent
from app.orchestration.query import (
    Citation,
    QueryAnswer,
    answer_question,
)
from app.retrieval.confidence import (
    CONFIDENCE, CONFLICTING_EVIDENCE, DOCUMENT_CONFLICT, LIMITED_EVIDENCE, LIMITED_SEARCH, STRUCTURED_CONFLICT,
)
from app.retrieval.limits import MAX_PUBLIC_AUDIT_SOURCES
from app.retrieval import telemetry
from app.retrieval.contracts import (
    DocumentCoverage,
    EvidenceOutcome,
    EvidencePack,
    LegOutcome,
    Reason,
    RetrievalMode,
    RetrievalRequest,
    RetrievalResult,
    StructuredFacts,
)
from app.retrieval.evidence import pack_evidence, unique_citations
from app.retrieval.packing import bounded_pack, packed_citation, source_key
from app.retrieval.quality import Candidate, assess_document, question_requirements
from app.retrieval.rewrite import EXACT_LIMIT, RewriteFailure, SearchQuestion, parse_dates, prepare_question
from app.stores.cache.search_cache import SearchCache, cached_keyword_search, cached_vector_search
from app.stores.keyword.search import KeywordUnavailable
from app.stores.metadata.errors import MetadataUnavailable
from app.stores.metadata.store import MetadataStore, ScopedAttendance, StoredChunk
from app.stores.vector.index import IndexFailure, VectorIndex

_NO_EVIDENCE = "No stored evidence answers this question."
_SEARCH_UNAVAILABLE = "The evidence search is unavailable."
_DOCUMENT_OMITTED = "The supporting source evidence could not be added."
_AGGREGATE_OMITTED = "The requested attendance aggregate is unavailable."
UNSUPPORTED_QUESTION = "This is not a supported attendance question."


@dataclass(frozen=True)
class DocumentAnswer:
    outcome: EvidenceOutcome
    answer: str
    citations: list[Citation]
    confidence: float
    retrieval_mode: Literal["document"] = "document"
    chunks: tuple[StoredChunk, ...] = ()
    reason: Reason | None = None
    evidence_pack: EvidencePack = EvidencePack()
    document_coverage: DocumentCoverage | None = None
    document_revision: str | None = None
    packing_ms: float = 0.0


def answer_document(
    store: MetadataStore,
    cache: SearchCache,
    index: VectorIndex,
    context: RequestContext,
    allowed_entities: Collection[str],
    question: str,
    *,
    on_date: str | None = None,
    entity_filter: str | None = None,
    question_window: tuple[str, str] | None = None,
    prepared: SearchQuestion | None = None,
    retry_once: bool = True,
) -> DocumentAnswer:
    """Return stored evidence for a document question. A vector failure is unavailable."""

    entities = _search_entities(entity_filter, allowed_entities)
    if not entities:
        return _unavailable(_NO_EVIDENCE)
    try:
        if prepared is None:
            prepared = prepare_question(question, on_date, question_window)
    except RewriteFailure as exc:
        return _document_failure(exc.reason)

    packing_ms = 0.0
    for _ in range(2 if retry_once else 1):
        revision = store.corpus_revision(context, entities)
        try:
            candidates, targets, degraded = _collect(
                store, cache, index, context, entities, prepared, revision,
                exact_status=classify_route(question) != "hybrid",
            )
            telemetry.count("candidates", len({candidate.chunk.id for candidate in candidates}))
            selection = assess_document(store, context, entities, prepared, candidates, targets,
                                        complete_status_roster=classify_route(question) != "hybrid")
            reason = selection.reason
            if degraded and reason in {"no_document_evidence", "insufficient_relevance", "incomplete_coverage"}:
                reason = degraded
            telemetry.count("selected_candidates", len(selection.candidates))
            if reason is None:
                packing_started = perf_counter()
                chunks = tuple(candidate.chunk for candidate in selection.candidates)
                fields, statuses, _ = question_requirements(prepared, targets)
                entries = pack_evidence(
                    (), chunks, {item.chunk.id: item.sources for item in selection.candidates},
                    clock_fields=fields,
                )
                coverage = DocumentCoverage(
                    fields=tuple("status" if name == "attendance_status" else name for name in fields),
                    employees=targets,
                    statuses=tuple(sorted("work_from_home" if status == "workfromhome" else status for status in statuses)),
                    window=prepared.window,
                )
                pack = bounded_pack(
                    entries,
                    required_employees=targets,
                    required_fields=(
                        "employee_id", "attendance_date",
                        *coverage.fields,
                    ),
                    required_statuses=coverage.statuses,
                )
                packing_ms += _elapsed_ms(packing_started)
                if not pack.entries:
                    reason = "evidence_budget"
                elif (statuses or fields or targets or re.search(r"\b(?:all|every)\b", prepared.text, re.I)) and (
                    {source_key(entry) for entry in entries} - {source_key(entry) for entry in pack.entries}
                ):
                    reason = "evidence_budget"
                else:
                    chosen = {entry.chunk_id for entry in pack.entries}
                    linked = [chunk for chunk in chunks if chunk.id in chosen and chunk.document_version is not None]
                    if linked and store.scoped_chunks_by_ids(
                        context, entities, [chunk.id for chunk in linked], window=prepared.window, employee_ids=targets,
                    ) != linked:
                        continue
        except IndexFailure:
            reason = "document_search_unavailable"
        except KeywordUnavailable:
            reason = "keyword_unavailable"
        except RewriteFailure as exc:
            reason = exc.reason
        if revision == store.corpus_revision(context, entities):
            break
    else:
        return replace(_document_failure("corpus_changed"), packing_ms=packing_ms)

    if reason is not None:
        return replace(_document_failure(reason), packing_ms=packing_ms)
    citations = unique_citations([packed_citation(entry) for entry in pack.entries])
    if displayed_fields := tuple(
        (field, label) for field, label in (
            ("check_in", "Check-in"), ("check_out", "Check-out"), ("total_hours", "Total hours"),
            ("status", "Status"), ("employee_name", "Employee name"), ("department", "Department"),
        ) if field in coverage.fields or (field == "status" and coverage.statuses and coverage.fields)
    ):
        lines = []
        for entry in pack.entries:
            facts = ", ".join(
                f"{label} {value.replace('_', ' ') if field == 'status' else value}" for field, label in displayed_fields
                if (value := getattr(entry, field)) is not None
            )
            if facts:
                lines.append(
                    f"{entry.attendance_date} {entry.employee_id or '[redacted]'}: {facts}. "
                    f"Source: {entry.source_file} {entry.source_page_or_row}"
                )
    elif coverage.statuses:
        lines = [
            f"{entry.attendance_date} {entry.employee_name or entry.employee_id} ({entry.employee_id}): "
            f"{(entry.status or '').replace('_', ' ')}. Source: {entry.source_file} {entry.source_page_or_row}"
            for entry in pack.entries
        ]
    else:
        lines = [
            " ".join(part for part in (
                item.attendance_date, item.employee_id, item.source_file, item.source_page_or_row
            ) if part)
            for item in citations
        ]
    packed_exact = {
        item.chunk.employee_id for item in selection.candidates
        if item.chunk.id in chosen and "keyword" in item.sources
    }
    confidence = selection.confidence
    partial = classify_route(question) == "document" and (
        not selection.complete or {source_key(entry) for entry in entries} - {source_key(entry) for entry in pack.entries}
    )
    if partial:
        lines.append("Showing selected matching records. Narrow the question for complete evidence.")
        confidence = min(confidence, CONFIDENCE["limited"])
    if degraded or not set(targets).issubset(packed_exact):
        confidence = min(confidence, CONFIDENCE["limited"])
    if confidence == CONFIDENCE["limited"]:
        lines.append(LIMITED_SEARCH if degraded == "document_search_unavailable" else LIMITED_EVIDENCE)
    return DocumentAnswer(
        outcome="answered",
        answer="\n".join(lines),
        citations=citations,
        confidence=confidence,
        reason="partial_evidence" if partial else degraded,
        chunks=tuple(chunk for chunk in chunks if chunk.id in chosen),
        evidence_pack=pack,
        document_coverage=replace(coverage, citation_ids=tuple(entry.citation_id for entry in pack.entries)),
        document_revision=revision,
        packing_ms=packing_ms,
    )


def _collect(
    store: MetadataStore,
    cache: SearchCache,
    index: VectorIndex,
    context: RequestContext,
    entities: Collection[str],
    question: SearchQuestion,
    revision: str,
    *, exact_status: bool = True,
) -> tuple[list[Candidate], tuple[str, ...], Reason | None]:
    targets = {employee_id: employee_id for employee_id in question.ids}
    for name in question.names:
        resolved = store.matching_employee_ids(context, entities, name, question.window)
        if len(resolved) > 1:
            raise RewriteFailure("ambiguous_employee")
        if not resolved:
            raise RewriteFailure("unresolved_employee")
        targets.setdefault(resolved[0], name)

    if len(entities) > 1:
        for employee_id in targets:
            matches = store.scoped_employee_entities(context, entities, employee_id, question.window)
            if len(matches) > 1:
                raise RewriteFailure("ambiguous_employee")

    candidates = []
    keyword_unavailable = False
    for employee_id, term in targets.items():
        try:
            chunks = cached_keyword_search(
                cache, store, context, entities, term,
                window=question.window, employee_ids=(employee_id,), limit=EXACT_LIMIT, revision=revision,
            )
        except KeywordUnavailable:
            keyword_unavailable = True
            continue
        if not chunks:
            raise RewriteFailure("unresolved_employee")
        candidates.extend(Candidate(chunk, ("keyword",)) for chunk in chunks)

    _, statuses, _ = question_requirements(question, tuple(targets))
    if statuses and exact_status:
        canonical = {"work_from_home" if status == "workfromhome" else status for status in statuses}
        exact = store.matching_status_chunks(context, entities, canonical, question.window, tuple(targets),
                                             limit=MAX_PUBLIC_AUDIT_SOURCES + 1)
        if len(exact) > MAX_PUBLIC_AUDIT_SOURCES:
            raise RewriteFailure("evidence_budget")
        candidates.extend(Candidate(chunk, ("keyword",)) for chunk in exact)

    try:
        vector = cached_vector_search(
            cache, index, store, context, entities, question.text,
            window=question.window, employee_ids=tuple(targets), revision=revision,
        )
    except IndexFailure as exc:
        telemetry.outcome("vector", exc.reason if exc.reason in {"semantic index not ready", "semantic corpus changed", "embedding collection schema mismatch", "dated index not ready", "vector store unavailable", "vector request budget exhausted"} else "embedding_or_index_failure")
        if not candidates:
            raise
        if keyword_unavailable:
            raise KeywordUnavailable("Neither search path verified every requested employee.") from None
        return candidates, tuple(targets), "document_search_unavailable"
    telemetry.outcome("vector", "succeeded")
    candidates.extend(Candidate(chunk, ("vector",), rank) for rank, chunk in enumerate(vector))
    if keyword_unavailable and not vector:
        raise KeywordUnavailable("Keyword search timed out.") from None
    return candidates, tuple(targets), "keyword_unavailable" if keyword_unavailable else None


@dataclass(frozen=True)
class HybridAnswer:
    outcome: EvidenceOutcome
    answer: str
    citations: list[Citation]
    confidence: float
    retrieval_mode: RetrievalMode
    present_employee_ids: list[str]
    departments: list[str]
    attended: int | None = None
    expected_days: int | None = None
    chunks: tuple[StoredChunk, ...] = ()
    scoped_evidence: tuple[ScopedAttendance, ...] = ()
    structured_outcome: LegOutcome = "not_run"
    document_outcome: LegOutcome = "not_run"
    document_reason: Reason | None = None
    structured_reason: Reason | None = None
    evidence_pack: EvidencePack = EvidencePack()
    document_coverage: DocumentCoverage | None = None
    document_revision: str | None = None
    structured_answer: str | None = None
    structured_citations: tuple[Citation, ...] = ()
    stage_ms: tuple[tuple[str, float], ...] = ()


def answer_hybrid(
    store: MetadataStore,
    cache: SearchCache,
    index: VectorIndex,
    context: RequestContext,
    allowed_entities: Collection[str],
    question: str,
    *,
    on_date: str | None = None,
    entity_filter: str | None = None,
    retry_once: bool = True,
) -> HybridAnswer:
    """Run both legs only for a hybrid question. A document failure keeps an answered row result."""

    is_hybrid = classify_route(question) == "hybrid"
    prepared = None
    reason = None
    question_dates = None
    if is_hybrid:
        try:
            prepared = prepare_question(question, on_date)
            question_dates = prepared.question_dates
        except RewriteFailure as exc:
            reason = exc.reason
            if reason in {"invalid_question_date", "conflicting_dates"}:
                question_dates = (None, False)
    entities = _search_entities(entity_filter, allowed_entities)
    for _ in range(2 if retry_once else 1):
        revision = None
        if is_hybrid and prepared is not None and entities:
            try:
                revision = store.corpus_revision(context, entities)
            except MetadataUnavailable:
                # Each leg still has its own availability and provenance checks.
                pass
        result = _answer_hybrid_once(
            store, cache, index, context, entities, question,
            on_date=on_date, entity_filter=entity_filter, is_hybrid=is_hybrid,
            prepared=prepared, reason=reason, question_dates=question_dates,
        )
        if "corpus_changed" in {result.structured_reason, result.document_reason}:
            continue
        if revision is None or "metadata_unavailable" in {result.structured_reason, result.document_reason}:
            return result
        try:
            if revision == store.corpus_revision(context, entities) and result.document_reason != "corpus_changed":
                return result
        except MetadataUnavailable:
            return _unverified_hybrid("metadata_unavailable", result.stage_ms)
    return _unverified_hybrid("corpus_changed", result.stage_ms)


def _unverified_hybrid(reason: Reason, stage_ms: tuple[tuple[str, float], ...]) -> HybridAnswer:
    return HybridAnswer(
        outcome="unavailable", answer=_SEARCH_UNAVAILABLE, citations=[], confidence=CONFIDENCE["unavailable"],
        retrieval_mode="structured", present_employee_ids=[], departments=[],
        structured_outcome="unavailable", document_outcome="unavailable",
        structured_reason=reason, document_reason=reason, stage_ms=stage_ms,
    )


def _unverified_rows(context: RequestContext) -> QueryAnswer:
    rows = QueryAnswer(
        outcome="unavailable", answer=_NO_EVIDENCE, confidence=CONFIDENCE["unavailable"],
        product_id=context.product_id, tenant_id=context.tenant_id, entity_id=context.entity_id,
        module=context.module, role=context.role,
    )
    rows._reason = "metadata_unavailable"
    return rows


def _answer_hybrid_once(
    store: MetadataStore,
    cache: SearchCache,
    index: VectorIndex,
    context: RequestContext,
    allowed_entities: Collection[str],
    question: str,
    *,
    on_date: str | None,
    entity_filter: str | None,
    is_hybrid: bool,
    prepared: SearchQuestion | None,
    reason: Reason | None,
    question_dates: tuple[tuple[str, str] | None, bool] | None,
) -> HybridAnswer:
    started = perf_counter()
    try:
        rows = answer_question(
            store, context, question, on_date=on_date, entity_filter=entity_filter,
            allowed_entities=allowed_entities, question_dates=question_dates,
        )
    except MetadataUnavailable:
        rows = _unverified_rows(context)
    stage_ms = (("structured", _elapsed_ms(started)),)
    if not is_hybrid:
        return _from_rows(rows, stage_ms=stage_ms)
    if reason is not None:
        return _from_rows(rows, _document_failure(reason), stage_ms=stage_ms)
    started = perf_counter()
    try:
        evidence = answer_document(
            store, cache, index, context, allowed_entities, question,
            on_date=on_date, entity_filter=entity_filter, prepared=prepared, retry_once=False,
        )
    except MetadataUnavailable:
        evidence = _document_failure("metadata_unavailable")
    stage_ms += (("document", _elapsed_ms(started)), ("document_packing", evidence.packing_ms))
    if rows.outcome == "answered":
        started = perf_counter()
        try:
            current_rows = answer_question(
                store, context, question, on_date=on_date, entity_filter=entity_filter,
                allowed_entities=allowed_entities, question_dates=question_dates,
            )
        except MetadataUnavailable:
            rows = _unverified_rows(context)
        else:
            if current_rows != rows or current_rows.scoped_evidence != rows.scoped_evidence:
                return _unverified_hybrid("corpus_changed", stage_ms + (("structured_recheck", _elapsed_ms(started)),))
        stage_ms += (("structured_recheck", _elapsed_ms(started)),)
    if rows.outcome == "answered" and evidence.outcome == "answered":
        return HybridAnswer(
            outcome="answered",
            answer=f"{rows.answer}\n{evidence.answer}",
            citations=unique_citations([*rows.citations, *evidence.citations]),
            confidence=min(rows.confidence, evidence.confidence),
            retrieval_mode="hybrid",
            present_employee_ids=list(rows.present_employee_ids),
            departments=list(rows.departments),
            attended=rows.attended,
            expected_days=rows.expected_days,
            chunks=evidence.chunks,
            scoped_evidence=rows.scoped_evidence,
            structured_outcome=rows.outcome,
            document_outcome=evidence.outcome,
            document_reason=evidence.reason,
            structured_reason=rows.reason,
            evidence_pack=evidence.evidence_pack,
            document_coverage=evidence.document_coverage,
            document_revision=evidence.document_revision,
            structured_answer=rows.answer,
            structured_citations=tuple(rows.citations),
            stage_ms=stage_ms,
        )
    if rows.outcome == "answered":
        return _from_rows(rows, evidence, stage_ms=stage_ms)
    if evidence.outcome == "answered":
        return HybridAnswer(
            outcome="answered",
            answer=(
                f"{STRUCTURED_CONFLICT}\n{evidence.answer}"
                if rows.reason == "conflicting_evidence" else
                f"{_AGGREGATE_OMITTED}\n{evidence.answer}" if structured_intent(question_tokens(question))
                in {"count_present", "count_status", "total_hours", "average", "highest_department", "highest_employee", "lowest"} else evidence.answer
            ),
            citations=list(evidence.citations),
            confidence=evidence.confidence,
            retrieval_mode="document",
            present_employee_ids=[],
            departments=[],
            chunks=evidence.chunks,
            scoped_evidence=rows.scoped_evidence,
            structured_outcome=rows.outcome,
            document_outcome=evidence.outcome,
            document_reason=evidence.reason,
            structured_reason=rows.reason,
            evidence_pack=evidence.evidence_pack,
            document_coverage=evidence.document_coverage,
            document_revision=evidence.document_revision,
            stage_ms=stage_ms,
        )
    return _from_rows(rows, evidence, stage_ms=stage_ms)


def _from_rows(
    rows: QueryAnswer,
    evidence: DocumentAnswer | None = None,
    *,
    stage_ms: tuple[tuple[str, float], ...] = (),
) -> HybridAnswer:
    answer = rows.answer
    if evidence is not None:
        if rows.outcome == "answered":
            notice = DOCUMENT_CONFLICT if evidence.reason == "conflicting_evidence" else _DOCUMENT_OMITTED
            answer = f"{answer}\n{notice}"
        elif rows.outcome == "unavailable" and rows.reason != "conflicting_evidence":
            if evidence.reason in {"ambiguous_employee", "conflicting_evidence", "document_search_unavailable", "keyword_unavailable", "metadata_unavailable"}:
                answer = evidence.answer
    return HybridAnswer(
        outcome=rows.outcome,
        answer=answer,
        citations=list(rows.citations),
        confidence=rows.confidence,
        retrieval_mode="structured",
        present_employee_ids=list(rows.present_employee_ids),
        departments=list(rows.departments),
        attended=rows.attended,
        expected_days=rows.expected_days,
        scoped_evidence=rows.scoped_evidence,
        structured_outcome=rows.outcome,
        document_outcome=evidence.outcome if evidence is not None else "not_run",
        document_reason=evidence.reason if evidence is not None else None,
        structured_reason=rows.reason,
        stage_ms=stage_ms,
    )


def _document_failure(reason: Reason) -> DocumentAnswer:
    message = {
        "ambiguous_employee": "More than one employee matches that name or ID. Select an entity or provide a unique employee ID.",
        "missing_employee": "Which employee's attendance evidence should I look up?",
        "missing_question_date": "Which attendance date or date range should I use?",
        "invalid_question_date": "Provide one valid attendance date or date range.",
        "unsupported_constraint": "This attendance restriction is unsupported. Ask for one positive status or a supported source field.",
        "conflicting_dates": "The question and date filter do not overlap.",
        "document_search_unavailable": _SEARCH_UNAVAILABLE,
        "keyword_unavailable": _SEARCH_UNAVAILABLE,
        "metadata_unavailable": _SEARCH_UNAVAILABLE,
        "evidence_budget": "The evidence could not fit within the response limit. Narrow the date range or employee scope.",
        "incomplete_coverage": "The requested attendance evidence is incomplete. Narrow the request or review the source records.",
        "corpus_changed": _SEARCH_UNAVAILABLE,
        "conflicting_evidence": CONFLICTING_EVIDENCE,
    }.get(reason, _NO_EVIDENCE)
    return _unavailable(message, reason)


def _unavailable(answer: str, reason: Reason = "no_document_evidence") -> DocumentAnswer:
    return DocumentAnswer(outcome="unavailable", answer=answer, citations=[], confidence=CONFIDENCE["unavailable"], reason=reason)


def _search_entities(
    entity_filter: str | None,
    allowed_entities: Collection[str],
) -> Collection[str]:
    """Use the filter entity when present. It is validated before this call."""

    if entity_filter is not None:
        return (entity_filter,) if entity_filter in allowed_entities else ()
    return allowed_entities


def _elapsed_ms(started: float) -> float:
    return round((perf_counter() - started) * 1000, 3)


def retrieve(
    request: RetrievalRequest,
    store: MetadataStore,
    cache: SearchCache,
    index: VectorIndex,
    *,
    retry_once: bool = True,
) -> RetrievalResult:
    """Run the selected retrieval legs with gateway-authorized constraints."""

    entities = request.effective_entities
    question = request.semantic_question or request.question
    if request.route == "none" or not entities:
        reason: Reason = "unsupported_question" if request.route == "none" else "empty_scope"
        mode = "document" if request.route == "document" else "structured"
        return RetrievalResult(
            request=request,
            retrieval_mode=mode,
            outcome="unavailable",
            answer=UNSUPPORTED_QUESTION if request.route == "none" else _NO_EVIDENCE,
            confidence=CONFIDENCE["unavailable"],
            reasons=(reason,),
        )

    document_pack = EvidencePack()
    document_coverage: DocumentCoverage | None = None
    document_revision: str | None = None
    structured_answer: str | None = None
    structured_citations: tuple[Citation, ...] = ()
    stage_ms: tuple[tuple[str, float], ...] = ()
    rows: tuple[ScopedAttendance, ...] = ()
    facts = StructuredFacts()
    structured_outcome: LegOutcome = "not_run"
    document_outcome: LegOutcome = "not_run"
    document_reason: Reason | None = None
    structured_reason: Reason | None = None
    started = perf_counter()
    if request.route == "document":
        result = answer_document(
            store, cache, index, request.scope, entities, question,
            on_date=request.on_date, retry_once=retry_once,
        )
        document_pack = result.evidence_pack
        document_coverage = result.document_coverage
        document_revision = result.document_revision
        stage_ms = (("document", _elapsed_ms(started)), ("document_packing", result.packing_ms))
        document_outcome = result.outcome
        document_reason = result.reason
    else:
        if request.route == "hybrid":
            result = answer_hybrid(
                store, cache, index, request.scope, entities, question,
                on_date=request.on_date, retry_once=retry_once,
            )
            document_pack = result.evidence_pack
            document_coverage = result.document_coverage
            document_revision = result.document_revision
            structured_answer = result.structured_answer
            structured_citations = result.structured_citations
            stage_ms = result.stage_ms
            structured_outcome = result.structured_outcome
            document_outcome = result.document_outcome
            document_reason = result.document_reason
            structured_reason = result.structured_reason
        else:
            try:
                _, question_dates, _ = parse_dates(question, request.on_date)
            except RewriteFailure as exc:
                return RetrievalResult(
                    request=request, retrieval_mode="structured", outcome="unavailable",
                    answer="No attendance evidence answers this question.", confidence=CONFIDENCE["unavailable"],
                    structured_outcome="unavailable", reasons=(exc.reason,),
                )
            result = answer_question(
                store, request.scope, question,
                on_date=request.on_date, allowed_entities=entities, question_dates=question_dates,
            )
            structured_outcome = result.outcome
            stage_ms = (("structured", _elapsed_ms(started)),)
            structured_reason = result.reason
        rows = result.scoped_evidence
        facts = StructuredFacts(
            present_employee_ids=tuple(result.present_employee_ids),
            departments=tuple(result.departments),
            attended=result.attended,
            expected_days=result.expected_days,
        )

    reasons: list[Reason] = []
    if structured_outcome == "unavailable":
        reasons.append(structured_reason or "no_structured_evidence")
    if document_reason is not None and document_reason not in reasons:
        reasons.append(document_reason)
    started = perf_counter()
    structured_entries = pack_evidence(rows, ())
    final_pack = bounded_pack(
        structured_entries, prefix=document_pack,
        required_fields=("employee_id", "entity_id", "attendance_date", "status"),
    ) if rows else document_pack
    packed_sources = {source_key(entry) for entry in final_pack.entries}
    structured_complete = all(source_key(entry) in packed_sources for entry in structured_entries)
    fixed_calculation = structured_intent(question_tokens(question)) in {
        "count_present", "count_status", "total_hours", "highest_department", "highest_employee", "lowest",
    }
    required_legs_answered = request.route != "hybrid" or (
        structured_outcome == document_outcome == "answered"
    )
    stage_ms += (("packing", _elapsed_ms(started)),)
    return RetrievalResult(
        request=request,
        retrieval_mode=result.retrieval_mode,
        outcome=result.outcome,
        answer=result.answer,
        confidence=result.confidence,
        citations=tuple(result.citations),
        facts=facts,
        evidence_pack=replace(final_pack, request_id=request.request_id),
        document_coverage=document_coverage,
        document_revision=document_revision,
        structured_answer=structured_answer,
        structured_citations=structured_citations,
        structured_evidence=structured_entries[:MAX_PUBLIC_AUDIT_SOURCES],
        generation_allowed=(
            request.route in {"document", "hybrid"}
            and document_outcome == "answered"
            and result.retrieval_mode == request.route
            and bool(final_pack.entries)
            and document_reason != "partial_evidence"
            and structured_complete
            and not fixed_calculation
            and required_legs_answered
        ),
        stage_ms=stage_ms,
        structured_outcome=structured_outcome,
        document_outcome=document_outcome,
        reasons=tuple(reasons),
    )
