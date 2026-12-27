"""Copy the verified local synthetic demo into a fresh Docker PostgreSQL/Qdrant deployment.

The source is a consistent SQLite snapshot. Identical vector IDs, model identity and
stored payloads are copied directly, so document re-embedding uses no hosted quota.
Existing unrelated destination data is rejected. A matching partial vector copy can resume.
"""

import argparse
import hashlib
import json
import math
import sqlite3
from datetime import UTC, datetime
from contextlib import closing
from pathlib import Path

from dotenv import dotenv_values
from qdrant_client import QdrantClient
from qdrant_client.models import Distance, PointStruct, VectorParams
from sqlalchemy import create_engine, select, text
from sqlalchemy.engine import make_url

from app.auth.keys import AuthSettings
from app.stores.metadata.models import Base
from app.stores.metadata.store import MetadataStore
from app.stores.vector.embedding import OpenRouterEmbedder
from app.stores.vector.index import VectorIndex
from scripts.backfill_retrieval_index import inventory


def normalized(value):
    if isinstance(value, datetime):
        return value.replace(tzinfo=UTC).isoformat() if value.tzinfo is None else value.astimezone(UTC).isoformat()
    raise TypeError("Unsupported migration value")


def table_rows(connection, table):
    return [dict(row) for row in connection.execute(select(table).order_by(*table.primary_key.columns)).mappings()]


def digest(rows):
    return hashlib.sha256(json.dumps(rows, sort_keys=True, separators=(",", ":"), default=normalized).encode()).hexdigest()


def copy_database(source, destination):
    Base.metadata.create_all(destination)
    counts = {}
    with source.connect() as input_db, destination.begin() as output_db:
        rows_by_table = {table: table_rows(input_db, table) for table in Base.metadata.sorted_tables}
        current = {table: table_rows(output_db, table) for table in Base.metadata.sorted_tables}
        if any(current.values()) and any(digest(current[table]) != digest(rows) for table, rows in rows_by_table.items()):
            raise RuntimeError("Destination contains different data; use a dedicated empty migration database.")
        if not any(current.values()):
            for table, rows in rows_by_table.items():
                if rows:
                    output_db.execute(table.insert(), rows)
        # Explicitly inserted SQLite record IDs must advance PostgreSQL's identity sequence.
        if output_db.dialect.name == "postgresql":
            output_db.execute(text("SELECT setval(pg_get_serial_sequence('attendance_records','id'), COALESCE(MAX(id), 1), MAX(id) IS NOT NULL) FROM attendance_records"))
        for table, rows in rows_by_table.items():
            if digest(table_rows(output_db, table)) != digest(rows):
                raise RuntimeError(f"Table verification failed: {table.name}")
            counts[table.name] = {"rows": len(rows), "digest": digest(rows)}
    return counts


def vectors_match(first, second):
    return (isinstance(first, list) and isinstance(second, list) and len(first) == len(second)
            and all(math.isclose(a, b, abs_tol=1e-6, rel_tol=1e-5) for a, b in zip(first, second, strict=True)))


def copy_collection(source, destination, index, expected_ids):
    collection = index.collection
    assert index.index_schema_status() == "schema_ready"
    assert source.count(collection, exact=True).count == len(expected_ids)
    if not destination.collection_exists(collection):
        destination.create_collection(collection, vectors_config=VectorParams(size=index.embedder.dimension, distance=Distance.COSINE))
    vectors = destination.get_collection(collection).config.params.vectors
    if not isinstance(vectors, VectorParams) or vectors.size != index.embedder.dimension or vectors.distance != Distance.COSINE:
        raise RuntimeError("Destination vector schema differs")
    copied = 0
    for start in range(0, len(expected_ids), 32):
        batch = expected_ids[start:start + 32]
        source_points = {str(point.id): point for point in source.retrieve(collection, batch, with_vectors=True)}
        if set(source_points) != set(batch):
            raise RuntimeError("Source point membership mismatch")
        existing = {str(point.id): point for point in destination.retrieve(collection, batch, with_vectors=True)}
        missing = []
        for identifier, point in source_points.items():
            if not index._valid_stored_vector(point.vector):
                raise RuntimeError("Source vector invalid")
            prior = existing.get(identifier)
            if prior is None:
                missing.append(PointStruct(id=point.id, vector=point.vector, payload=point.payload))
            elif prior.payload != point.payload or not vectors_match(prior.vector, point.vector):
                raise RuntimeError("Destination point differs; refusing to overwrite")
        if missing:
            destination.upsert(collection, missing, wait=True)
            copied += len(missing)
        verified = {str(point.id): point for point in destination.retrieve(collection, batch, with_vectors=True)}
        if set(verified) != set(source_points) or any(verified[k].payload != source_points[k].payload or not vectors_match(verified[k].vector, source_points[k].vector) for k in source_points):
            raise RuntimeError("Destination point verification failed")
    if destination.count(collection, exact=True).count != len(expected_ids):
        raise RuntimeError("Destination collection contains unexpected points")
    return {"collection": collection, "dimension": index.embedder.dimension, "distance": "Cosine",
            "copied": copied, "verified": len(expected_ids)}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--destination-env", type=Path, required=True)
    parser.add_argument("--snapshot", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    args = parser.parse_args()
    local = AuthSettings()
    if not local.qdrant_path or local.qdrant_url or local.retrieval_embedding_provider != "openrouter":
        raise SystemExit("Expected approved local persistent semantic deployment")
    sqlite_path = Path(make_url(local.attendance_database_url).database).resolve()
    if not sqlite_path.is_file() or sqlite_path == args.snapshot.resolve():
        raise SystemExit("Specify a separate SQLite snapshot path")
    config = dotenv_values(args.destination_env)
    url = make_url(config["DATABASE_URL"])
    if url.get_backend_name() != "postgresql" or url.host != "postgres" or url.database != "attendance_semantic":
        raise SystemExit("Expected dedicated attendance_semantic Docker database")
    host_url = url.set(host="127.0.0.1", port=5432)
    args.snapshot.parent.mkdir(parents=True, exist_ok=True)
    if not args.snapshot.exists():
        with closing(sqlite3.connect(sqlite_path.as_uri() + "?mode=ro", uri=True)) as original, closing(sqlite3.connect(args.snapshot)) as snapshot:
            original.backup(snapshot)
            if snapshot.execute("PRAGMA integrity_check").fetchone() != ("ok",):
                raise RuntimeError("SQLite snapshot integrity check failed")
    source_store = MetadataStore(f"sqlite:///{args.snapshot.resolve().as_posix()}", initialize=False)
    target_engine = create_engine(host_url)
    source_index_client = QdrantClient(path=local.qdrant_path)
    target_index_client = QdrantClient(url="http://127.0.0.1:6333", timeout=15)
    try:
        scopes, source_inventory = inventory(source_store, local)
        ids = sorted({identifier for scope in scopes for identifier in source_store.scoped_chunk_ids(scope, (scope.entity_id,), None)})
        assert len(ids) == source_inventory["accepted_chunks"]
        embedder = OpenRouterEmbedder(local.openrouter_api_key.get_secret_value(), local.retrieval_embedding_model,
                                     local.retrieval_embedding_dimension, local.retrieval_embedding_timeout_seconds)
        hosted = VectorIndex(source_index_client, embedder)
        baseline = VectorIndex(source_index_client)
        for index in (hosted, baseline):
            for scope in scopes:
                index.verified_scope_revision(source_store, scope, (scope.entity_id,), verify_vectors=True)
        counts = copy_database(source_store.engine, target_engine)
        results = [copy_collection(source_index_client, target_index_client, index, ids) for index in (hosted, baseline)]
        target_store = MetadataStore(host_url.render_as_string(hide_password=False), initialize=False)
        try:
            _, target_inventory = inventory(target_store, local)
            if source_inventory != target_inventory:
                raise RuntimeError("PostgreSQL inventory differs from source snapshot")
            for selected in (VectorIndex(target_index_client, embedder), VectorIndex(target_index_client)):
                for scope in scopes:
                    selected.verified_scope_revision(target_store, scope, (scope.entity_id,), verify_vectors=True)
        finally:
            target_store.engine.dispose()
        assert embedder.calls == 0
        report = {"status": "verified", "inventory": source_inventory, "tables": counts, "vectors": results, "embedding_api_calls": 0}
        args.report.write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(json.dumps({"status": "verified", "counts": source_inventory["counts"], "accepted": len(ids), "vectors": results, "embedding_api_calls": 0}))
    finally:
        source_index_client.close(); target_index_client.close(); source_store.engine.dispose(); target_engine.dispose()


if __name__ == "__main__":
    main()
