"""Bounded retrieval events for the service's internal logging sink."""

import json
import logging
from datetime import UTC, datetime

from app.retrieval.contracts import RetrievalRequest, RetrievalResult
from app.retrieval.limits import MAX_PACKED_ENTRIES, RETRIEVAL_VERSION

_LOG = logging.getLogger("attendance.retrieval")


def emit_retrieval(
    request: RetrievalRequest, result: RetrievalResult | None, elapsed_ms: float,
    *, rendering: str = "deterministic",
) -> None:
    entities = sorted(request.effective_entities)
    scope = request.scope
    event = {
        "request_id": request.request_id,
        "timestamp": datetime.now(UTC).isoformat(),
        "product_id": scope.product_id,
        "tenant_id": scope.tenant_id,
        "module": scope.module,
        "role": scope.role,
        "classification": scope.classification,
        "entity_ids": entities[:32],
        "entity_count": len(entities),
        "route": request.route,
        "mode": result.retrieval_mode if result else None,
        "retrieval_version": RETRIEVAL_VERSION,
        "rendering": rendering,
        "stage_ms": {**(dict(result.stage_ms) if result else {}), "total": elapsed_ms},
        "packed_sources": [
            {"document_id": entry.document_id, "record_id": entry.record_id, "chunk_id": entry.chunk_id}
            for entry in result.packed_evidence[:MAX_PACKED_ENTRIES]
        ] if result else [],
        "structured": result.structured_outcome if result else (
            "unavailable" if request.route in {"structured", "hybrid"} else "not_run"
        ),
        "document": result.document_outcome if result else (
            "unavailable" if request.route in {"document", "hybrid"} else "not_run"
        ),
        "fallback": result.reasons if result else ("metadata_unavailable",),
        "confidence": result.confidence if result else 0,
        "outcome": result.outcome if result else "unavailable",
    }
    _LOG.info("retrieval %s", json.dumps(event, ensure_ascii=True, separators=(",", ":")))
