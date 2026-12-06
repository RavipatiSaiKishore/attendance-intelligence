"""Exact keyword search over stored chunks.

The term is passed to SQL as a bound parameter. Product, tenant, module,
classification, and the allowed entities are filters, not part of the term.
"""

from __future__ import annotations

from collections.abc import Collection

from app.domain.models import RequestContext
from app.stores.metadata.errors import MetadataUnavailable
from app.stores.metadata.store import MetadataStore, StoredChunk


class KeywordUnavailable(RuntimeError):
    """The exact lookup timed out and may have a healthy vector fallback."""


def search_exact(
    store: MetadataStore,
    context: RequestContext,
    allowed_entities: Collection[str],
    term: str,
    *,
    window: tuple[str, str] | None = None,
    employee_ids: tuple[str, ...] = (),
    limit: int | None = None,
) -> list[StoredChunk]:
    stripped = term.strip()
    if stripped == "":
        return []
    try:
        return store.matching_chunks(
            context, allowed_entities, stripped, window=window, employee_ids=employee_ids, limit=limit,
        )
    except MetadataUnavailable as exc:
        if exc.timed_out:
            raise KeywordUnavailable("Keyword search timed out.") from None
        raise
