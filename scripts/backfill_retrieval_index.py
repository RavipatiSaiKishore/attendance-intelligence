"""Inventory, upgrade and verify active demo-tenant points without reimporting files."""

import argparse
import hashlib
import json
from pathlib import Path

from sqlalchemy import func, select
from sqlalchemy.engine import make_url

from app.auth.context import ALLOWED_MODULE
from app.auth.keys import AuthSettings, default_registry
from app.domain.models import RequestContext
from app.stores.metadata.models import AttendanceRecordRow, ChunkRow, DocumentRow
from app.stores.metadata.store import MetadataStore
from app.stores.vector.embedding import EmbeddingFailure, document_projection
from app.stores.vector.index import IndexFailure, build_vector_index
from app.retrieval.limits import VECTOR_SEARCH_LIMIT


def inventory(store: MetadataStore, settings: AuthSettings) -> tuple[list[RequestContext], dict]:
    registry = default_registry(settings)
    scopes = []
    for key in (settings.tenant_a_api_key, settings.tenant_b_api_key):
        caller = registry.authenticate(key)
        if caller is None or not caller.entity_ids:
            raise IndexFailure("configured demo scope unavailable")
        for entity in sorted(caller.entity_ids):
            scopes.append(RequestContext(product_id=caller.product_id, tenant_id=caller.tenant_id, entity_id=entity,
                                         module=ALLOWED_MODULE, role=caller.role, classification=caller.classification))
    authorized = {(s.product_id, s.tenant_id, s.entity_id, s.module, s.classification) for s in scopes}
    with store.engine.connect() as connection:
        active = connection.execute(select(DocumentRow.id, DocumentRow.version, DocumentRow.product_id, DocumentRow.tenant_id,
                                           DocumentRow.entity_id, DocumentRow.module, DocumentRow.classification).where(DocumentRow.status == "active")).all()
        if any(tuple(row[2:]) not in authorized for row in active):
            raise IndexFailure("active document outside configured demo scopes")
        counts = {table.__tablename__: connection.execute(select(func.count()).select_from(table)).scalar_one()
                  for table in (DocumentRow, AttendanceRecordRow, ChunkRow)}
        accepted = connection.execute(select(func.count()).select_from(ChunkRow).join(DocumentRow, DocumentRow.id == ChunkRow.document_id)
                                      .where(DocumentRow.status == "active", ChunkRow.review_status == "accepted")).scalar_one()
    report = {"counts": counts, "scopes": [], "active_documents": len(active), "accepted_chunks": accepted}
    manifest = []
    represented_documents = set()
    for scope in scopes:
        entities = (scope.entity_id,)
        docs = store.active_document_ids(scope, entities)
        ids = store.scoped_chunk_ids(scope, entities, None)
        represented_documents.update(docs)
        projections = set()
        for doc in docs:
            chunks = store.searchable_document_chunks(scope, entities, doc)
            for chunk in chunks:
                try:
                    digest = hashlib.sha256(document_projection(chunk).encode()).hexdigest() if settings.retrieval_embedding_provider == "openrouter" else "local"
                except EmbeddingFailure as exc:
                    raise IndexFailure(str(exc)) from None
                projections.add(digest)
                manifest.append((chunk.id, chunk.document_id, chunk.document_version, digest))
        report["scopes"].append({"tenant": scope.tenant_id, "entity": scope.entity_id, "classification": scope.classification,
                                 "documents": len(docs), "chunks": len(ids), "distinct_projections": len(projections)})
    if represented_documents != {row[0] for row in active} or len(manifest) != accepted or len({entry[0] for entry in manifest}) != accepted:
        raise IndexFailure("canonical scope inventory mismatch")
    report["corpus_digest"] = hashlib.sha256(json.dumps([sorted(tuple(row) for row in active), sorted(manifest)]).encode()).hexdigest()
    return scopes, report


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--dry-run", action="store_true", help="Read SQL inventory only; no Qdrant or model calls")
    modes.add_argument("--verify-only", action="store_true", help="Check existing points without embedding")
    args = parser.parse_args()
    settings = AuthSettings()
    database = make_url(settings.attendance_database_url)
    if database.get_backend_name() == "sqlite" and (not database.database or database.database == ":memory:" or not Path(database.database).is_file()):
        raise SystemExit("Backfill requires an existing persistent SQLite database.")
    if not args.dry_run and not (settings.qdrant_url.strip() or settings.qdrant_path.strip()):
        raise SystemExit("Set QDRANT_URL or QDRANT_PATH to a persistent index before running backfill.")
    if args.verify_only and settings.qdrant_path.strip() and not Path(settings.qdrant_path).is_dir():
        raise SystemExit("Target Qdrant directory does not exist.")
    store = MetadataStore(settings.attendance_database_url, initialize=False)
    index = None
    try:
        scopes, before = inventory(store, settings)
        print(json.dumps({"inventory": before}), flush=True)
        if args.dry_run:
            return
        index = build_vector_index(
            settings.qdrant_url, timeout_seconds=settings.retrieval_vector_timeout_seconds,
            embedding_origin=settings.ollama_base_url, embedding_model=settings.retrieval_embedding_model,
            embedding_dimension=settings.retrieval_embedding_dimension,
            embedding_provider=settings.retrieval_embedding_provider,
            embedding_timeout_seconds=settings.retrieval_embedding_timeout_seconds,
            openrouter_api_key=settings.openrouter_api_key.get_secret_value(), qdrant_path=settings.qdrant_path,
        )
        if not args.verify_only:
            # Old databases may not yet contain the additive metadata tables used by legacy indexing.
            from app.stores.metadata.models import Base
            Base.metadata.create_all(store.engine)
        elif index.index_schema_status() != "schema_ready":
            raise IndexFailure("target collection schema not ready")
        for scope in scopes:
            entities = (scope.entity_id,)
            label = {"tenant": scope.tenant_id, "entity": scope.entity_id}
            if not args.verify_only:
                try:
                    counts = index.backfill_scope(store, scope, entities)
                except IndexFailure:
                    # Report the durable work even after a partial provider failure.
                    ids = store.scoped_chunk_ids(scope, entities, None)
                    verified = 0
                    try:
                        if index.index_schema_status() == "schema_ready":
                            for start in range(0, len(ids), VECTOR_SEARCH_LIMIT):
                                chunks = store.scoped_chunks_by_ids(scope, entities, ids[start:start + VECTOR_SEARCH_LIMIT])
                                verified += len(index._existing_ids(chunks))
                        else:
                            verified = None
                    except IndexFailure:
                        verified = None
                    print(json.dumps({**label, "expected": len(ids), "verified_after_failure": verified,
                                      "remaining": len(ids) - verified if verified is not None else None}), flush=True)
                    raise
                print(json.dumps({**label, **counts}), flush=True)
            revision = index.verified_scope_revision(store, scope, entities, verify_vectors=True)
            print(json.dumps({**label, "verified_revision": revision}), flush=True)
        _, after = inventory(store, settings)
        if after != before:
            raise IndexFailure("corpus changed during migration")
        total_points = index.client.count(index.collection, exact=True).count if index.client.collection_exists(index.collection) else 0
        if total_points != before["accepted_chunks"]:
            raise IndexFailure("collection point count differs from the active accepted corpus")
        print(json.dumps({"status": "verified", "collection": index.collection, "dimensions": index.embedder.dimension,
                          "schema": index.index_schema_status(), "expected": before["accepted_chunks"], "collection_points": total_points,
                          "provider_calls": getattr(index.embedder, "calls", 0), "input_tokens": getattr(index.embedder, "input_tokens", 0)}), flush=True)
    except IndexFailure as exc:
        raise SystemExit(f"Vector backfill incomplete: {exc.reason}. Resume after resolving the failure.") from None
    finally:
        if index is not None:
            index.client.close()
        store.engine.dispose()


if __name__ == "__main__":
    main()
