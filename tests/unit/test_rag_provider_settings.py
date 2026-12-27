"""Phase 0 provider settings and safe staged activation."""

import pytest
from pydantic import ValidationError
from qdrant_client.models import Distance, VectorParams

from app.auth.keys import AuthSettings
from app.generation.providers import build_provider
from app.stores.vector.index import build_vector_index


@pytest.fixture(autouse=True)
def clean_provider_environment(monkeypatch):
    for field in AuthSettings.model_fields:
        monkeypatch.delenv(field.upper(), raising=False)
        monkeypatch.delenv(field, raising=False)


def settings(**overrides):
    return AuthSettings(_env_file=None, **overrides)


def test_legacy_embedding_settings_and_separate_timeout():
    default = settings()
    assert default.retrieval_embedding_provider == "token_hash"
    assert default.retrieval_embedding_dimension == 32
    legacy = settings(retrieval_embedding_model="nomic-embed-text", retrieval_vector_timeout_seconds=7)
    assert legacy.retrieval_embedding_provider == "ollama"
    assert legacy.retrieval_embedding_dimension == 768
    assert legacy.retrieval_embedding_timeout_seconds == 7
    index = build_vector_index(
        embedding_provider=legacy.retrieval_embedding_provider,
        embedding_origin=legacy.ollama_base_url, embedding_model=legacy.retrieval_embedding_model,
        embedding_dimension=legacy.retrieval_embedding_dimension, embedding_timeout_seconds=12,
    )
    assert index.embedder.timeout == 12


def test_hosted_settings_validate_without_dispatching_calls():
    configured = settings(
        retrieval_embedding_provider="openrouter", retrieval_embedding_model="qwen/qwen3-embedding-8b",
        retrieval_embedding_dimension=4096, openrouter_api_key="test-router-key",
        generation_provider="groq", generation_model="qwen/qwen3.8-27b", groq_api_key="test-groq-key",
        generation_timeout_seconds=15, generation_deadline_seconds=20,
    )
    assert configured.retrieval_embedding_dimension == 4096
    assert "test-router-key" not in repr(configured)
    assert "test-groq-key" not in repr(configured)
    index = build_vector_index(embedding_provider=configured.retrieval_embedding_provider,
                               embedding_model=configured.retrieval_embedding_model,
                               embedding_dimension=configured.retrieval_embedding_dimension,
                               openrouter_api_key=configured.openrouter_api_key.get_secret_value())
    assert index.embedder.dimension == 4096
    assert index.collection != "attendance_chunks"
    assert build_provider("groq", "", configured.generation_model, timeout=15, groq_api_key="test-groq-key") is not None
    with pytest.raises(ValueError, match="GROQ_API_KEY"):
        build_provider("groq", "", configured.generation_model, timeout=15)


@pytest.mark.parametrize("overrides", [
    {"retrieval_embedding_provider": "token_hash", "retrieval_embedding_model": "nomic-embed-text"},
    {"retrieval_embedding_provider": "token_hash", "retrieval_embedding_dimension": 768},
    {"retrieval_embedding_provider": "ollama"},
    {"retrieval_embedding_provider": "ollama", "retrieval_embedding_model": "nomic-embed-text", "ollama_base_url": "https://example.org"},
    {"retrieval_embedding_model": "qwen/qwen3-embedding-8b"},
    {"retrieval_embedding_provider": "openrouter", "retrieval_embedding_model": "qwen/qwen3-embedding-8b", "retrieval_embedding_dimension": 32},
    {"retrieval_embedding_provider": "openrouter", "retrieval_embedding_model": "qwen/qwen3-embedding-8b", "retrieval_embedding_dimension": 4096, "openrouter_api_key": ""},
    {"retrieval_embedding_provider": "openrouter", "retrieval_embedding_model": "qwen/qwen3-embedding-8b", "retrieval_embedding_dimension": 4096, "openrouter_api_key": "invalid secret"},
    {"retrieval_embedding_timeout_seconds": 0},
    {"generation_provider": "groq", "generation_model": "wrong-model", "groq_api_key": "test-key"},
    {"generation_provider": "groq", "generation_model": "qwen/qwen3.8-27b", "groq_api_key": ""},
    {"generation_provider": "groq", "generation_model": "qwen/qwen3.8-27b", "groq_api_key": "test-key", "generation_timeout_seconds": 10, "generation_deadline_seconds": 8},
    {"generation_provider": "groq", "generation_model": "qwen/qwen3.8-27b", "groq_api_key": "test-key", "generation_secondary_provider": "ollama"},
    {"generation_secondary_provider": "ollama"},
])
def test_reject_invalid_provider_configuration_without_exposing_secrets(overrides):
    with pytest.raises(ValidationError) as failure:
        settings(**overrides)
    assert "invalid secret" not in str(failure.value)
    assert "test-key" not in str(failure.value)


def test_index_health_distinguishes_missing_schema_and_last_embedding_call():
    index = build_vector_index(embedding_provider="token_hash")
    assert index.index_schema_status() == "missing"
    assert index.last_embedding_call == "not_checked"
    index.client.create_collection(index.collection, vectors_config=VectorParams(size=32, distance=Distance.DOT))
    assert index.index_schema_status() == "schema_mismatch"
    assert index.last_embedding_call == "not_checked"
    index.client.delete_collection(index.collection)
    index._prepare()
    assert index.index_schema_status() == "schema_ready"
    assert len(index._embed("attendance")) == 32
    assert index.last_embedding_call == "succeeded"


def test_health_reports_configuration_without_disclosing_keys(monkeypatch):
    from fastapi.testclient import TestClient
    from app import main
    from app.stores.metadata.store import MetadataStore

    configured = settings(openrouter_api_key="test-router-key", groq_api_key="test-groq-key")
    monkeypatch.setattr(main, "AuthSettings", lambda: configured)
    with TestClient(main.create_app(store=MetadataStore("sqlite:///:memory:"))) as client:
        response = client.get("/health")
    assert response.status_code == 200
    assert response.json()["embedding_provider_configured"] == "token_hash"
    assert response.json()["generation_provider_configured"] == "disabled"
    assert response.json()["embedding_index_readiness"] == "not_ready"
    assert response.json()["embedding_last_call"] == "not_checked"
    assert response.json()["openrouter_credentials"] == response.json()["groq_credentials"] == "present"
    assert "test-router-key" not in response.text and "test-groq-key" not in response.text


def test_local_qdrant_factory_persists_and_rejects_dual_configuration(tmp_path):
    path = str(tmp_path / "qdrant")
    with pytest.raises(ValidationError, match="QDRANT_URL or QDRANT_PATH"):
        settings(qdrant_url="http://localhost:6333", qdrant_path=path)
    index = build_vector_index(qdrant_path=path)
    index._prepare()
    index.client.close()
    reopened = build_vector_index(qdrant_path=path)
    try:
        assert reopened.index_schema_status() == "schema_ready"
    finally:
        reopened.client.close()
