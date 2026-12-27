"""Process entrypoint. /health is open. Every other route checks the API key first."""

from __future__ import annotations

import hashlib
import uuid

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy import select

from app.api.routes.export import router as export_router
from app.api.routes.feedback import router as feedback_router
from app.api.routes.ingest import router as ingest_router
from app.api.routes.query import router as query_router
from app.audit.store import QueryAuditStore
from app.audit.attestation import ResponseAttestations
from app.auth.keys import AuthSettings, default_registry
from app.auth.context import ALLOWED_MODULE
from app.domain.models import RequestContext
from app.feedback import FeedbackStore
from app.generation.contracts import GenerationProvider
from app.generation.coordinator import GenerationCoordinator, ProviderTarget
from app.generation.providers import build_provider
from app.ingestion.errors import IngestConflict, IngestError, OCRUnavailable
from app.ingestion.limits import MAX_UPLOAD_BYTES
from app.stores.cache.search_cache import SearchCache, build_search_cache
from app.stores.metadata.errors import MetadataUnavailable
from app.stores.metadata.models import ChunkRow, DocumentRow, IngestJobRow
from app.stores.metadata.store import MetadataStore
from app.stores.vector.index import VectorIndex, build_vector_index


def _dependency_status(probe) -> str:
    try:
        probe()
    except Exception:
        return "unavailable"
    return "up"


def _table_probe(engine, id_column) -> None:
    with engine.connect() as connection:
        connection.execute(select(id_column).limit(1))


def _provider_target(
    injected: GenerationProvider | None, kind: str, origin: str, model: str, timeout: float,
    *, groq_api_key: str = "",
) -> ProviderTarget | None:
    if injected is not None:
        return ProviderTarget(injected, timeout, "injected", "test-provider", "test-provider")
    provider = build_provider(kind, origin, model, timeout=timeout, groq_api_key=groq_api_key)
    if provider is None:
        return None
    if kind == "groq":
        return ProviderTarget(provider, timeout, "groq", model, model)
    return ProviderTarget(
        provider, timeout, "ollama", "local-model", hashlib.sha256(model.encode("utf-8")).hexdigest(),
    )


def create_app(
    store: MetadataStore | None = None,
    registry=None,
    vector_index: VectorIndex | None = None,
    search_cache: SearchCache | None = None,
    generation_provider: GenerationProvider | None = None,
    generation_secondary_provider: GenerationProvider | None = None,
    audit_store: QueryAuditStore | None = None,
) -> FastAPI:
    settings = AuthSettings()
    generation = GenerationCoordinator(
        _provider_target(
            generation_provider, settings.generation_provider, settings.ollama_base_url,
            settings.generation_model, settings.generation_timeout_seconds,
            groq_api_key=settings.groq_api_key.get_secret_value(),
        ),
        _provider_target(
            generation_secondary_provider, settings.generation_secondary_provider, settings.generation_secondary_base_url,
            settings.generation_secondary_model, settings.generation_secondary_timeout_seconds,
        ),
        deadline_seconds=settings.generation_deadline_seconds,
        max_concurrency=settings.generation_max_concurrency,
        output_bytes=settings.generation_max_output_bytes,
        prompt_version=settings.generation_prompt_version,
        cooldown_seconds=settings.generation_cooldown_seconds,
    )
    selected_index = vector_index or build_vector_index(
        settings.qdrant_url, timeout_seconds=settings.retrieval_vector_timeout_seconds,
        embedding_origin=settings.ollama_base_url, embedding_model=settings.retrieval_embedding_model,
        embedding_dimension=settings.retrieval_embedding_dimension,
        embedding_provider=settings.retrieval_embedding_provider,
        embedding_timeout_seconds=settings.retrieval_embedding_timeout_seconds,
        openrouter_api_key=settings.openrouter_api_key.get_secret_value(),
        qdrant_path=settings.qdrant_path,
    )
    application = FastAPI(
        title="Attendance Intelligence",
        version="0.1.0",
        summary="Attendance API. Protected routes require an API key and request scope.",
        description=(
            "Local demo keys are not production credentials. "
            "Send X-API-Key and the scope fields. Health is the only open route."
        ),
        servers=[{"url": "http://localhost:8000"}],
        max_body_size=MAX_UPLOAD_BYTES + 1024 * 1024,
    )
    application.state.store = store or MetadataStore(
        settings.attendance_database_url, timeout_seconds=settings.retrieval_metadata_timeout_seconds,
    )
    application.state.generation = generation
    application.state.query_budget_seconds = settings.query_budget_seconds
    application.state.groq_api_key = settings.groq_api_key
    application.state.query_audit = audit_store or QueryAuditStore(application.state.store.engine)
    application.state.response_attestations = ResponseAttestations(settings)
    application.state.feedback_store = FeedbackStore(application.state.store)
    application.state.registry = registry or default_registry(settings)
    application.state.vector_index = selected_index
    application.state.search_cache = search_cache or build_search_cache(
        settings.redis_url, timeout_seconds=settings.retrieval_redis_timeout_seconds,
    )

    @application.middleware("http")
    async def add_request_id(request: Request, call_next):
        request.state.request_id = str(uuid.uuid4())
        response = await call_next(request)
        response.headers["X-Request-ID"] = request.state.request_id
        if clarification := getattr(request.state, "clarification", None):
            response.headers["X-Attendance-Clarification"] = clarification
        return response

    @application.exception_handler(HTTPException)
    async def http_failed(request: Request, exc: HTTPException) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": exc.detail, "request_id": getattr(request.state, "request_id", ""),
                     **({"job_id": request.state.ingest_job_id} if hasattr(request.state, "ingest_job_id") else {})},
            headers=exc.headers,
        )

    @application.exception_handler(RequestValidationError)
    async def invalid_request(request: Request, exc: RequestValidationError) -> JSONResponse:
        return JSONResponse(
            status_code=422,
            content={
                "detail": (
                    "invalid_feedback_body" if request.url.path == "/feedback" or request.url.path.startswith("/feedback/")
                    else _redact(exc.errors())
                ),
                "request_id": getattr(request.state, "request_id", ""),
            },
        )

    @application.exception_handler(IngestError)
    async def ingest_failed(request: Request, exc: IngestError) -> JSONResponse:
        return JSONResponse(
            status_code=503 if isinstance(exc, OCRUnavailable) else 409 if isinstance(exc, IngestConflict) else 400,
            content={"detail": str(exc), "request_id": request.state.request_id,
                     **({"job_id": request.state.ingest_job_id} if hasattr(request.state, "ingest_job_id") else {})},
        )

    @application.exception_handler(MetadataUnavailable)
    async def metadata_failed(request: Request, exc: MetadataUnavailable) -> JSONResponse:
        return JSONResponse(
            status_code=503,
            content={"detail": "attendance_metadata_unavailable", "request_id": request.state.request_id},
        )

    @application.get("/health")
    def health() -> dict[str, str]:
        state = application.state
        engine = state.store.engine
        queue = _dependency_status(lambda: _table_probe(engine, IngestJobRow.id))
        schema_status = state.vector_index.index_schema_status()
        readiness = "not_verified" if schema_status == "schema_ready" else "not_ready"
        if schema_status == "schema_ready" and state.vector_index.requires_verified_readiness:
            try:
                for key in (settings.tenant_a_api_key, settings.tenant_b_api_key):
                    caller = state.registry.authenticate(key)
                    if caller is None or not caller.entity_ids:
                        raise ValueError("configured scope unavailable")
                    context = RequestContext(product_id=caller.product_id, tenant_id=caller.tenant_id,
                                             entity_id=min(caller.entity_ids), module=ALLOWED_MODULE,
                                             role=caller.role, classification=caller.classification)
                    state.vector_index.verified_scope_revision(state.store, context, caller.entity_ids)
                readiness = "ready"
            except Exception:
                readiness = "not_ready"
        return {
            "service": "up",
            "database": _dependency_status(lambda: _table_probe(engine, DocumentRow.id)),
            "queue": "synchronous" if queue == "up" else queue,
            "cache": state.search_cache.health_status(),
            "search": _dependency_status(lambda: _table_probe(engine, ChunkRow.id)),
            "vector": _dependency_status(state.vector_index.client.get_collections),
            "embedding_provider_configured": settings.retrieval_embedding_provider or "token_hash",
            "openrouter_credentials": "present" if settings.openrouter_api_key.get_secret_value().strip() else "absent",
            "embedding_index_schema": schema_status,
            "embedding_index_readiness": readiness,
            "embedding_last_call": state.vector_index.last_embedding_call,
            "embedding_collection": state.vector_index.collection,
            "embedding_dimension": str(state.vector_index.embedder.dimension),
            "query_budget_seconds": str(state.query_budget_seconds),
            "embedding_provider_calls": str(getattr(state.vector_index.embedder, "calls", 0)),
            "generation_provider_configured": settings.generation_provider,
            "groq_credentials": "present" if settings.groq_api_key.get_secret_value().strip() else "absent",
            **generation.diagnostics(),
        }

    application.include_router(ingest_router)
    application.include_router(query_router)
    application.include_router(feedback_router)
    application.include_router(export_router)
    return application


def _redact(value: object) -> object:
    """Drop submitted values so a validation error cannot echo an API key."""

    if isinstance(value, dict):
        sanitized = {key: _redact(item) for key, item in value.items() if key not in {"input", "ctx"}}
        if value.get("type") == "extra_forbidden":
            # The final location component is a caller-supplied field name.
            sanitized["loc"] = list(value["loc"][:-1])
        return sanitized
    if isinstance(value, list):
        return [_redact(item) for item in value]
    if isinstance(value, str | int | float | bool) or value is None:
        return value
    return str(value)


app = create_app()
