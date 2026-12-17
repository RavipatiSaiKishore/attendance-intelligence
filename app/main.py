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
from app.feedback import FeedbackStore
from app.generation.contracts import GenerationProvider
from app.generation.coordinator import GenerationCoordinator, ProviderTarget
from app.generation.providers import build_provider
from app.ingestion.errors import IngestConflict, IngestError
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
) -> ProviderTarget | None:
    if injected is not None:
        return ProviderTarget(injected, timeout, "injected", "test-provider", "test-provider")
    provider = build_provider(kind, origin, model, timeout=timeout)
    if provider is None:
        return None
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
    application = FastAPI(
        title="Attendance Intelligence",
        version="0.1.0",
        summary="Attendance API. Protected routes require an API key and request scope.",
        description=(
            "Local demo keys are not production credentials. "
            "Send X-API-Key and the scope fields. Health is the only open route."
        ),
        servers=[{"url": "http://localhost:8000"}],
    )
    application.state.store = store or MetadataStore(
        settings.attendance_database_url, timeout_seconds=settings.retrieval_metadata_timeout_seconds,
    )
    application.state.generation = generation
    application.state.groq_api_key = settings.groq_api_key
    application.state.query_audit = audit_store or QueryAuditStore(application.state.store.engine)
    application.state.response_attestations = ResponseAttestations(settings)
    application.state.feedback_store = FeedbackStore(application.state.store)
    application.state.registry = registry or default_registry(settings)
    application.state.vector_index = vector_index or build_vector_index(
        settings.qdrant_url, timeout_seconds=settings.retrieval_vector_timeout_seconds,
        embedding_origin=settings.ollama_base_url, embedding_model=settings.retrieval_embedding_model,
        embedding_dimension=settings.retrieval_embedding_dimension,
    )
    application.state.search_cache = search_cache or build_search_cache(
        settings.redis_url, timeout_seconds=settings.retrieval_redis_timeout_seconds,
    )

    @application.middleware("http")
    async def add_request_id(request: Request, call_next):
        request.state.request_id = str(uuid.uuid4())
        response = await call_next(request)
        response.headers["X-Request-ID"] = request.state.request_id
        return response

    @application.exception_handler(HTTPException)
    async def http_failed(request: Request, exc: HTTPException) -> JSONResponse:
        return JSONResponse(
            status_code=exc.status_code,
            content={"detail": exc.detail, "request_id": getattr(request.state, "request_id", "")},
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
            status_code=409 if isinstance(exc, IngestConflict) else 400,
            content={"detail": str(exc), "request_id": request.state.request_id},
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
        return {
            "service": "up",
            "database": _dependency_status(lambda: _table_probe(engine, DocumentRow.id)),
            "queue": "synchronous" if queue == "up" else queue,
            "cache": state.search_cache.health_status(),
            "search": _dependency_status(lambda: _table_probe(engine, ChunkRow.id)),
            "vector": _dependency_status(state.vector_index.client.get_collections),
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
