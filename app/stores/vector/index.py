"""Qdrant index for accepted chunks. Points are written only after SQLite commits."""

from __future__ import annotations

from array import array
from collections.abc import Collection
from heapq import nsmallest
from math import isfinite
from datetime import date
from hashlib import sha256
from uuid import uuid4
import json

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
from app.retrieval import telemetry
from app.retrieval.limits import VECTOR_SEARCH_LIMIT as SEARCH_LIMIT
from app.stores.metadata.store import MetadataStore, StoredChunk
from app.stores.vector.embedding import Embedder, EmbeddingFailure, LocalEmbedder, OllamaEmbedder, OpenRouterEmbedder, document_projection

COLLECTION = "attendance_chunks"
PAYLOAD_VERSION = 2
VECTOR_ID_BATCH = 1024


class IndexFailure(Exception):
    """The metadata rows are already saved. The vector write did not finish."""

    def __init__(self, reason: str) -> None:
        self.reason = reason
        super().__init__(reason)


class VectorIndex:
    def __init__(self, client: QdrantClient, embedder: Embedder | None = None, *, timeout_seconds: int = 5) -> None:
        self.client = client
        self.embedder = embedder or LocalEmbedder()
        self.collection = getattr(self.embedder, "collection", COLLECTION)
        self.last_embedding_call = "not_checked"
        self.last_search_diagnostics: dict = {}
        self.timeout_seconds = timeout_seconds
        self.write_revision = uuid4().hex

    def _read(self, operation, *args, **kwargs):
        if telemetry.remaining(self.timeout_seconds) < self.timeout_seconds:
            telemetry.outcome("budget", "vector_skipped")
            raise IndexFailure("vector request budget exhausted")
        telemetry.count("qdrant_reads")
        with telemetry.timed("qdrant"):
            return operation(*args, **kwargs)

    @property
    def requires_verified_readiness(self) -> bool:
        return isinstance(self.embedder, OpenRouterEmbedder)

    def verified_scope_revision(self, store: MetadataStore, context: RequestContext,
                                entities: Collection[str], *, window=None, employee_ids=(), verify_vectors: bool | None = None) -> str:
        """Derive model-specific readiness from canonical chunks and actual points, not legacy markers."""
        if verify_vectors is None:
            verify_vectors = self.requires_verified_readiness
        telemetry.count("index_readiness_checks")
        before = store.corpus_revision(context, entities)
        ids = store.scoped_chunk_ids(context, entities, window, employee_ids)
        manifest = []
        if ids:
            schema = self.index_schema_status()
            if schema != "schema_ready":
                telemetry.outcome("index_readiness", schema)
                raise IndexFailure("semantic index not ready")
        for start in range(0, len(ids), SEARCH_LIMIT):
            batch = ids[start:start + SEARCH_LIMIT]
            chunks = store.scoped_chunks_by_ids(context, entities, batch, window=window, employee_ids=employee_ids)
            if [chunk.id for chunk in chunks] != batch:
                raise IndexFailure("semantic corpus changed")
            points = self._verified_points(chunks, verify_vectors=verify_vectors)
            if set(points) != set(batch):
                telemetry.outcome("index_readiness", "incomplete")
                raise IndexFailure("semantic index not ready")
            manifest.extend((chunk_id, points[chunk_id]) for chunk_id in batch)
        if before != store.corpus_revision(context, entities) or ids != store.scoped_chunk_ids(context, entities, window, employee_ids):
            raise IndexFailure("semantic corpus changed")
        telemetry.outcome("index_readiness", "verified")
        return sha256(json.dumps([self.collection, before, manifest], separators=(",", ":")).encode()).hexdigest()

    def index_schema_status(self) -> str:
        """Check collection schema without embedding text or implying corpus completeness."""
        try:
            if not self._read(self.client.collection_exists, self.collection):
                return "missing"
            vectors = self._read(self.client.get_collection, self.collection).config.params.vectors
            if not isinstance(vectors, VectorParams) or vectors.size != self.embedder.dimension or vectors.distance != Distance.COSINE:
                return "schema_mismatch"
        except Exception:
            return "unavailable"
        return "schema_ready"

    def index_document(
        self,
        store: MetadataStore,
        context: RequestContext,
        document_id: str,
        superseded_ids: list[str],
    ) -> None:
        """Delete points for the superseded documents, then embed accepted chunks that have no point."""

        self._prepare()
        active = set(store.active_document_ids(context, (context.entity_id,)))
        for old_id in superseded_ids:
            if old_id not in active:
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
        self.last_search_diagnostics = {}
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
        hosted = isinstance(self.embedder, OpenRouterEmbedder)
        ready_revision = self.verified_scope_revision(store, context, entities, window=window, employee_ids=employee_ids) if hosted else None
        if hosted and expected != store.scoped_chunk_ids(context, entities, window, employee_ids):
            raise IndexFailure("semantic corpus changed")
        try:
            if not self._read(self.client.collection_exists, self.collection):
                if hosted:
                    raise IndexFailure("semantic index not ready")
                if window is not None:
                    raise IndexFailure("dated index not ready")
                return []
            if self.index_schema_status() != "schema_ready":
                raise IndexFailure("embedding collection schema mismatch")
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
            if hosted:
                filters.must.extend([
                    FieldCondition(key="embedding_identity", match=MatchValue(value=self.embedder.identity)),
                    FieldCondition(key="projection_version", match=MatchValue(value=self.embedder.projection_version)),
                    FieldCondition(key="payload_version", match=MatchValue(value=PAYLOAD_VERSION)),
                ])
            best = []
            indexed = 0
            scoped_filters = []
            for start in range(0, len(expected), VECTOR_ID_BATCH):
                ids = expected[start:start + VECTOR_ID_BATCH]
                scoped_filter = Filter(must=[*filters.must, HasIdCondition(has_id=ids)])
                if window is not None or hosted:
                    count = self._read(self.client.count, collection_name=self.collection, count_filter=scoped_filter, exact=True)
                    indexed += count.count
                    if count.count != len(ids):
                        self.last_search_diagnostics = {"expected": len(expected), "indexed": indexed, "complete": False}
                        raise IndexFailure("semantic index not ready" if hosted else "dated index not ready")
                scoped_filters.append(scoped_filter)
            query = self._embed(question)
            for scoped_filter in scoped_filters:
                found = self._read(self.client.query_points,
                    collection_name=self.collection,
                    query=query,
                    query_filter=scoped_filter,
                    limit=SEARCH_LIMIT,
                )
                eligible = [(-point.score, str(point.id)) for point in found.points if isfinite(point.score)]
                best = nsmallest(SEARCH_LIMIT, [*best, *eligible])
            self.last_search_diagnostics = {"expected": len(expected), "indexed": indexed if window is not None or hosted else None,
                                            "returned": len(best), "top_score": -best[0][0] if best else None}
        except IndexFailure:
            raise
        except Exception as exc:
            raise IndexFailure("vector store unavailable") from exc
        if hosted:
            if (ready_revision != self.verified_scope_revision(store, context, entities, window=window, employee_ids=employee_ids)
                or expected != store.scoped_chunk_ids(context, entities, window, employee_ids)):
                raise IndexFailure("semantic corpus changed")
        telemetry.count("vector_ranked_candidates", len(best))
        return store.scoped_chunks_by_ids(
            context, entities, [point_id for _, point_id in best],
            window=window, employee_ids=employee_ids,
        )

    def backfill_scope(
        self, store: MetadataStore, context: RequestContext, allowed_entities: Collection[str]
    ) -> dict[str, int]:
        """Upgrade missing and legacy points for active documents in the supplied scope."""
        self._prepare()
        totals = {"attempted": 0, "succeeded": 0, "skipped": 0}
        projected_vectors: dict[str, list[float]] = {}
        for document_id in store.active_document_ids(context, allowed_entities):
            counts = self._write_missing(store, context, document_id, allowed_entities, projected_vectors=projected_vectors)
            for key in totals:
                totals[key] += counts[key]
        # A different model may have been active when a source was superseded.
        for document_id in store.superseded_scope_document_ids(context, allowed_entities):
            if document_id not in store.active_document_ids(context, allowed_entities):
                self._delete_document(document_id)
        return totals

    def _write_missing(
        self, store: MetadataStore, context: RequestContext, document_id: str, allowed_entities: Collection[str],
        *, projected_vectors: dict[str, list[float]] | None = None,
    ) -> dict[str, int]:
        chunks = store.searchable_document_chunks(context, allowed_entities, document_id)
        existing = set()
        for start in range(0, len(chunks), SEARCH_LIMIT):
            existing.update(self._existing_ids(chunks[start:start + SEARCH_LIMIT]))
        for chunk in chunks:
            if chunk.id in existing:
                continue
            if self.requires_verified_readiness and projected_vectors is not None:
                try:
                    digest = sha256(document_projection(chunk).encode()).hexdigest()
                except EmbeddingFailure as exc:
                    raise IndexFailure(str(exc)) from None
                vector = projected_vectors.get(digest)
                if vector is None:
                    vector = self._embed(chunk.text, chunk=chunk)
                    projected_vectors[digest] = vector
            else:
                vector = self._embed(chunk.text, chunk=chunk)
            if len(vector) != self.embedder.dimension:
                raise IndexFailure("embedding dimension mismatch")
            if self.requires_verified_readiness and document_id not in store.active_document_ids(context, allowed_entities):
                raise IndexFailure("semantic corpus changed")
            self._upsert(chunk, vector)
        if self.requires_verified_readiness:
            current = store.searchable_document_chunks(context, allowed_entities, document_id)
            if current != chunks or document_id not in store.active_document_ids(context, allowed_entities):
                raise IndexFailure("semantic corpus changed")
            for start in range(0, len(current), SEARCH_LIMIT):
                batch = current[start:start + SEARCH_LIMIT]
                if self._existing_ids(batch) != {chunk.id for chunk in batch}:
                    raise IndexFailure("semantic index not ready")
        else:
            store.mark_indexed(document_id, PAYLOAD_VERSION)
        return {"attempted": len(chunks) - len(existing), "succeeded": len(chunks) - len(existing), "skipped": len(existing)}

    def _prepare(self) -> None:
        try:
            if not self._read(self.client.collection_exists, self.collection):
                try:
                    self.client.create_collection(
                        collection_name=self.collection,
                        vectors_config=VectorParams(size=self.embedder.dimension, distance=Distance.COSINE),
                    )
                except Exception:
                    if not self._read(self.client.collection_exists, self.collection):
                        raise
            info = self._read(self.client.get_collection, self.collection)
            vectors = info.config.params.vectors
        except IndexFailure:
            raise
        except Exception as exc:
            raise IndexFailure("vector store unavailable") from exc
        if not isinstance(vectors, VectorParams) or vectors.size != self.embedder.dimension:
            raise IndexFailure("embedding dimension mismatch")
        if vectors.distance != Distance.COSINE:
            raise IndexFailure("embedding distance mismatch")

    def _existing_ids(self, chunks: list[StoredChunk]) -> set[str]:
        return set(self._verified_points(chunks, verify_vectors=self.requires_verified_readiness))

    def _verified_points(self, chunks: list[StoredChunk], *, verify_vectors: bool = False) -> dict[str, str]:
        if not chunks:
            return {}
        try:
            expected = {chunk.id: self._payload(chunk) for chunk in chunks}
            records = self._read(self.client.retrieve, collection_name=self.collection, ids=list(expected), with_vectors=verify_vectors)
        except EmbeddingFailure as exc:
            raise IndexFailure(str(exc)) from None
        except Exception as exc:
            raise IndexFailure("vector store unavailable") from exc
        return {
            str(record.id): (
                str((record.payload or {}).get("write_revision", "legacy"))
                + (":" + self._vector_direction_digest(record.vector) if verify_vectors else "")
            ) for record in records
            if str(record.id) in expected and all((record.payload or {}).get(key) == value for key, value in expected[str(record.id)].items())
            and (not self.requires_verified_readiness or isinstance((record.payload or {}).get("write_revision"), str) and bool(record.payload["write_revision"]))
            and (not verify_vectors or self._valid_stored_vector(record.vector))
        }

    @staticmethod
    def _vector_direction_digest(vector: list[float]) -> str:
        # Local Qdrant may rescale vectors during cosine search. Fingerprint direction,
        # which determines cosine ranking, while tolerating normalization roundoff.
        scale = max((abs(value) for value in vector), default=0) or 1
        direction = array("f", (round(value / scale, 6) or 0.0 for value in vector))
        return sha256(direction.tobytes()).hexdigest()

    def _valid_stored_vector(self, vector: object) -> bool:
        return (isinstance(vector, list) and len(vector) == self.embedder.dimension
                and all(type(value) in {int, float} and isfinite(value) for value in vector)
                and (not self.requires_verified_readiness or any(vector)))

    def _payload(self, chunk: StoredChunk) -> dict:
        payload = {
            "product_id": chunk.product_id, "tenant_id": chunk.tenant_id, "entity_id": chunk.entity_id,
            "module": chunk.module, "classification": chunk.classification, "document_id": chunk.document_id,
            "payload_version": PAYLOAD_VERSION, "employee_id": chunk.employee_id,
            "attendance_day": date.fromisoformat(chunk.attendance_date).toordinal() if chunk.attendance_date else None,
        }
        if isinstance(self.embedder, OpenRouterEmbedder):
            payload.update(embedding_identity=self.embedder.identity, projection_version=self.embedder.projection_version,
                           document_version=chunk.document_version,
                           projection_digest=sha256(document_projection(chunk).encode()).hexdigest())
        return payload

    def _upsert(self, chunk: StoredChunk, vector: list[float]) -> None:
        try:
            payload = self._payload(chunk)
            if self.requires_verified_readiness:
                payload["write_revision"] = uuid4().hex
            self.client.upsert(
                collection_name=self.collection,
                points=[
                    PointStruct(
                        id=chunk.id,
                        vector=vector,
                        payload=payload,
                    )
                ],
            )
        except Exception as exc:
            raise IndexFailure("vector store unavailable") from exc
        self.write_revision = uuid4().hex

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
        self.write_revision = uuid4().hex

    def _embed(self, text: str, *, chunk: StoredChunk | None = None) -> list[float]:
        try:
            telemetry.count("embedding_attempts")
            with telemetry.timed("embedding"):
                vector = self.embedder.embed_document(chunk) if chunk is not None and isinstance(self.embedder, OpenRouterEmbedder) else self.embedder.embed(text)
            if len(vector) != self.embedder.dimension:
                raise IndexFailure("embedding dimension mismatch")
            if not self._valid_stored_vector(vector):
                raise EmbeddingFailure("embedding invalid response")
        except EmbeddingFailure as exc:
            self.last_embedding_call = "failed"
            telemetry.outcome("embedding", str(exc) if str(exc) in {
                "embedding timeout", "embedding authentication failed", "embedding access denied",
                "embedding credits exhausted", "embedding model unavailable", "embedding rate limited",
                "embedding upstream unavailable", "embedding invalid request", "embedding invalid response",
                "embedding provider busy", "embedding invalid input", "embedding invalid query input",
            } else "embedding_failed")
            raise IndexFailure(str(exc)) from None
        except IndexFailure:
            self.last_embedding_call = "failed"
            telemetry.outcome("embedding", "embedding_failed")
            raise
        except Exception as exc:
            self.last_embedding_call = "failed"
            telemetry.outcome("embedding", "embedding_failed")
            raise IndexFailure("embedding failed") from exc
        self.last_embedding_call = "succeeded"
        telemetry.outcome("embedding", "succeeded")
        return vector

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
    embedding_provider: str | None = None, embedding_timeout_seconds: float | None = None,
    openrouter_api_key: str = "",
    qdrant_path: str = "",
) -> VectorIndex:
    """Use remote Qdrant, a local persistent directory, or memory for tests."""
    if qdrant_url.strip() and qdrant_path.strip():
        raise ValueError("Configure either QDRANT_URL or QDRANT_PATH, not both.")

    kind = embedding_provider if embedding_provider is not None else ("ollama" if embedding_model else "token_hash")
    if kind not in {"token_hash", "ollama", "openrouter"}:
        raise ValueError("Unsupported embedding provider.")
    if kind == "token_hash" and embedding_model:
        raise ValueError("Token-hash embedding requires an empty model.")
    embedder = OllamaEmbedder(
        embedding_origin, embedding_model, embedding_dimension,
        timeout_seconds if embedding_timeout_seconds is None else embedding_timeout_seconds,
    ) if kind == "ollama" else None
    if kind == "openrouter":
        embedder = OpenRouterEmbedder(openrouter_api_key, embedding_model, embedding_dimension,
                                    timeout_seconds if embedding_timeout_seconds is None else embedding_timeout_seconds)
    if qdrant_url.strip():
        client = QdrantClient(url=qdrant_url.strip(), timeout=timeout_seconds)
    elif qdrant_path.strip():
        client = QdrantClient(path=qdrant_path.strip())
    else:
        client = QdrantClient(location=":memory:")
    return VectorIndex(client, embedder, timeout_seconds=timeout_seconds)
