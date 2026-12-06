"""Qdrant index for accepted chunks. Points are written only after SQLite commits."""

from __future__ import annotations

from collections.abc import Collection
from heapq import nsmallest
from math import isfinite
from datetime import date

from qdrant_client import QdrantClient
from qdrant_client.models import (
    Distance,
    FieldCondition,
    Filter,
    FilterSelector,
    HasIdCondition,
    MatchAny,
    MatchValue,
    PointStruct,
    Range,
    VectorParams,
)

from app.domain.models import RequestContext
from app.retrieval.limits import VECTOR_SEARCH_LIMIT as SEARCH_LIMIT
from app.stores.metadata.store import MetadataStore, StoredChunk
from app.stores.vector.embedding import Embedder, LocalEmbedder, OllamaEmbedder

COLLECTION = "attendance_chunks"
PAYLOAD_VERSION = 2
VECTOR_ID_BATCH = 1024


class IndexFailure(Exception):
    """The metadata rows are already saved. The vector write did not finish."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


class VectorIndex:
    def __init__(self, client: QdrantClient, embedder: Embedder | None = None) -> None:
        self.client = client
        self.embedder = embedder or LocalEmbedder()
        self.collection = getattr(self.embedder, "collection", COLLECTION)

    def index_document(
        self,
        store: MetadataStore,
        context: RequestContext,
        document_id: str,
        superseded_ids: list[str],
    ) -> None:
        """Delete points for the superseded documents, then embed accepted chunks that have no point."""

        self._prepare()
        for old_id in superseded_ids:
            self._delete_document(old_id)
        self._write_missing(store, context, document_id, (context.entity_id,))

    def retry_document(self, store: MetadataStore, context: RequestContext, document_id: str) -> None:
        """Embed accepted chunks that still have no point. Does not insert attendance rows."""

        self._prepare()
        self._write_missing(store, context, document_id, (context.entity_id,))

    def search_similar(
        self,
        store: MetadataStore,
        context: RequestContext,
        allowed_entities: Collection[str],
        question: str,
        *,
        window: tuple[str, str] | None = None,
        employee_ids: tuple[str, ...] = (),
    ) -> list[StoredChunk]:
        if question.strip() == "":
            return []
        entities = sorted({entity.strip() for entity in allowed_entities if entity.strip()})
        if not entities:
            return []
        expected = store.scoped_chunk_ids(context, entities, window, employee_ids)
        if not expected:
            return []
        # SQL availability and scope failures are metadata failures, not vector outages.
        active_sources = store.active_document_ids(context, entities)
        if not active_sources:
            return []
        try:
            if not self.client.collection_exists(self.collection):
                if window is not None:
                    raise IndexFailure("dated index not ready")
                return []
            filters = self._scope_filter(context, entities)
            filters.must.append(FieldCondition(key="document_id", match=MatchAny(any=active_sources)))
            if employee_ids:
                filters.must.append(FieldCondition(key="employee_id", match=MatchAny(any=list(employee_ids))))
            if window is not None:
                filters.must.extend([
                    FieldCondition(key="payload_version", match=MatchValue(value=PAYLOAD_VERSION)),
                    FieldCondition(key="attendance_day", range=Range(
                        gte=date.fromisoformat(window[0]).toordinal(),
                        lte=date.fromisoformat(window[1]).toordinal(),
                    )),
                ])
            query = self._embed(question)
            best = []
            for start in range(0, len(expected), VECTOR_ID_BATCH):
                ids = expected[start:start + VECTOR_ID_BATCH]
                scoped_filter = Filter(must=[*filters.must, HasIdCondition(has_id=ids)])
                if window is not None:
                    count = self.client.count(collection_name=self.collection, count_filter=scoped_filter, exact=True)
                    if count.count != len(ids):
                        raise IndexFailure("dated index not ready")
                found = self.client.query_points(
                    collection_name=self.collection,
                    query=query,
                    query_filter=scoped_filter,
                    limit=SEARCH_LIMIT,
                )
                eligible = [(-point.score, str(point.id)) for point in found.points if isfinite(point.score)]
                best = nsmallest(SEARCH_LIMIT, [*best, *eligible])
        except IndexFailure:
            raise
        except Exception as exc:
            raise IndexFailure("vector store unavailable") from exc
        return store.scoped_chunks_by_ids(
            context, entities, [point_id for _, point_id in best],
            window=window, employee_ids=employee_ids,
        )

    def backfill_scope(
        self, store: MetadataStore, context: RequestContext, allowed_entities: Collection[str]
    ) -> None:
        """Upgrade missing and legacy points for active documents in the supplied scope."""
        self._prepare()
        for document_id in store.active_document_ids(context, allowed_entities):
            self._write_missing(store, context, document_id, allowed_entities)

    def _write_missing(
        self, store: MetadataStore, context: RequestContext, document_id: str, allowed_entities: Collection[str],
    ) -> None:
        chunks = store.searchable_document_chunks(context, allowed_entities, document_id)
        existing = set()
        for start in range(0, len(chunks), SEARCH_LIMIT):
            existing.update(self._existing_ids([chunk.id for chunk in chunks[start:start + SEARCH_LIMIT]]))
        for chunk in chunks:
            if chunk.id in existing:
                continue
            vector = self._embed(chunk.text)
            if len(vector) != self.embedder.dimension:
                raise IndexFailure("embedding dimension mismatch")
            self._upsert(chunk, vector)
        store.mark_indexed(document_id, PAYLOAD_VERSION)

    def _prepare(self) -> None:
        try:
            if not self.client.collection_exists(self.collection):
                self.client.create_collection(
                    collection_name=self.collection,
                    vectors_config=VectorParams(size=self.embedder.dimension, distance=Distance.COSINE),
                )
                return
            info = self.client.get_collection(self.collection)
            size = info.config.params.vectors.size
        except IndexFailure:
            raise
        except Exception as exc:
            raise IndexFailure("vector store unavailable") from exc
        if size != self.embedder.dimension:
            raise IndexFailure("embedding dimension mismatch")

    def _existing_ids(self, chunk_ids: list[str]) -> set[str]:
        if not chunk_ids:
            return set()
        try:
            records = self.client.retrieve(collection_name=self.collection, ids=chunk_ids)
        except Exception as exc:
            raise IndexFailure("vector store unavailable") from exc
        return {
            str(record.id) for record in records
            if (record.payload or {}).get("payload_version") == PAYLOAD_VERSION
        }

    def _upsert(self, chunk: StoredChunk, vector: list[float]) -> None:
        try:
            self.client.upsert(
                collection_name=self.collection,
                points=[
                    PointStruct(
                        id=chunk.id,
                        vector=vector,
                        payload={
                            "product_id": chunk.product_id,
                            "tenant_id": chunk.tenant_id,
                            "entity_id": chunk.entity_id,
                            "module": chunk.module,
                            "classification": chunk.classification,
                            "document_id": chunk.document_id,
                            "payload_version": PAYLOAD_VERSION,
                            "employee_id": chunk.employee_id,
                            "attendance_day": (
                                date.fromisoformat(chunk.attendance_date).toordinal()
                                if chunk.attendance_date else None
                            ),
                        },
                    )
                ],
            )
        except Exception as exc:
            raise IndexFailure("vector store unavailable") from exc

    def _delete_document(self, document_id: str) -> None:
        try:
            self.client.delete(
                collection_name=self.collection,
                points_selector=FilterSelector(
                    filter=Filter(
                        must=[FieldCondition(key="document_id", match=MatchValue(value=document_id))]
                    )
                ),
            )
        except Exception as exc:
            raise IndexFailure("vector store unavailable") from exc

    def _embed(self, text: str) -> list[float]:
        try:
            return self.embedder.embed(text)
        except IndexFailure:
            raise
        except Exception as exc:
            raise IndexFailure("embedding failed") from exc

    @staticmethod
    def _scope_filter(context: RequestContext, entities: list[str]) -> Filter:
        return Filter(
            must=[
                FieldCondition(key="product_id", match=MatchValue(value=context.product_id)),
                FieldCondition(key="tenant_id", match=MatchValue(value=context.tenant_id)),
                FieldCondition(key="module", match=MatchValue(value=context.module)),
                FieldCondition(key="classification", match=MatchValue(value=context.classification)),
                FieldCondition(key="entity_id", match=MatchAny(any=entities)),
            ]
        )


def build_vector_index(
    qdrant_url: str = "", *, timeout_seconds: int = 5,
    embedding_origin: str = "", embedding_model: str = "", embedding_dimension: int = 768,
) -> VectorIndex:
    """Use Compose Qdrant when a URL is configured. Tests and local runs use memory."""

    if qdrant_url.strip():
        client = QdrantClient(url=qdrant_url.strip(), timeout=timeout_seconds)
    else:
        client = QdrantClient(location=":memory:")
    embedder = OllamaEmbedder(embedding_origin, embedding_model, embedding_dimension, timeout_seconds) if embedding_model else None
    return VectorIndex(client, embedder)
