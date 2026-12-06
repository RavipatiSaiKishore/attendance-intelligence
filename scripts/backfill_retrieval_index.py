"""Upgrade active demo-tenant Qdrant points without importing attendance files again."""

from app.auth.context import ALLOWED_MODULE
from app.auth.keys import AuthSettings, default_registry
from app.domain.models import RequestContext
from app.stores.metadata.store import MetadataStore
from app.stores.vector.index import IndexFailure, build_vector_index


def main() -> None:
    settings = AuthSettings()
    if not settings.qdrant_url.strip():
        raise SystemExit("Set QDRANT_URL to the persistent index before running backfill.")
    registry = default_registry(settings)
    store = MetadataStore(settings.attendance_database_url)
    index = build_vector_index(
        settings.qdrant_url, timeout_seconds=settings.retrieval_vector_timeout_seconds,
        embedding_origin=settings.ollama_base_url, embedding_model=settings.retrieval_embedding_model,
        embedding_dimension=settings.retrieval_embedding_dimension,
    )
    for key in (settings.tenant_a_api_key, settings.tenant_b_api_key):
        caller = registry.authenticate(key)
        if caller is None or not caller.entity_ids:
            raise SystemExit("The configured demo scope could not be resolved.")
        context = RequestContext(
            product_id=caller.product_id,
            tenant_id=caller.tenant_id,
            entity_id=min(caller.entity_ids),
            module=ALLOWED_MODULE,
            role=caller.role,
            classification=caller.classification,
        )
        try:
            index.backfill_scope(store, context, caller.entity_ids)
        except IndexFailure:
            raise SystemExit("Vector backfill could not finish. It can be retried.") from None
    print("Retrieval index backfill complete.")


if __name__ == "__main__":
    main()
