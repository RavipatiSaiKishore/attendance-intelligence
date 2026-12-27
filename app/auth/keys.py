"""Local demo API keys. The raw key is compared and then discarded. Only key_id is safe to log."""

from __future__ import annotations

import hashlib
import hmac
from dataclasses import dataclass
from typing import Literal

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.generation.contracts import DEFAULT_PROMPT_VERSION, MAX_PROVIDER_OUTPUT_BYTES
from app.generation.providers import is_local_ollama_model, local_ollama_endpoint

OPENROUTER_EMBEDDING_MODEL = "qwen/qwen3-embedding-8b"
OPENROUTER_EMBEDDING_DIMENSION = 4096
GROQ_GENERATION_MODEL = "qwen/qwen3.8-27b"


class AuthSettings(BaseSettings):
    """Demo key material. Override with TENANT_A_API_KEY and TENANT_B_API_KEY."""

    model_config = SettingsConfigDict(env_file=".env", extra="ignore", hide_input_in_errors=True)

    tenant_a_api_key: str = Field(default="local-demo-tenant-a", min_length=1)
    tenant_b_api_key: str = Field(default="local-demo-tenant-b", min_length=1)
    attendance_database_url: str = "sqlite:///./attendance.db"
    qdrant_url: str = ""
    qdrant_path: str = ""
    redis_url: str = ""
    query_budget_seconds: float = Field(default=90, ge=30, le=100)
    retrieval_vector_timeout_seconds: int = Field(default=5, ge=1, le=60)
    retrieval_embedding_provider: Literal["token_hash", "ollama", "openrouter"] | None = None
    retrieval_embedding_model: str = ""
    retrieval_embedding_dimension: int = Field(default=768, ge=1, le=4096)
    retrieval_embedding_timeout_seconds: float | None = Field(default=None, gt=0, le=60)
    openrouter_api_key: SecretStr = SecretStr("")
    retrieval_redis_timeout_seconds: float = Field(default=2, gt=0, le=60)
    retrieval_metadata_timeout_seconds: int = Field(default=5, ge=1, le=60)
    generation_provider: Literal["disabled", "ollama", "groq"] = "disabled"
    ollama_base_url: str = "http://localhost:11434"
    groq_api_key: SecretStr = SecretStr("")
    generation_model: str = ""
    generation_timeout_seconds: float = Field(default=5, gt=0, le=60)
    generation_deadline_seconds: float = Field(default=8, gt=0, le=60)
    generation_max_concurrency: int = Field(default=4, ge=1, le=32)
    generation_max_output_bytes: int = Field(default=MAX_PROVIDER_OUTPUT_BYTES, ge=1, le=MAX_PROVIDER_OUTPUT_BYTES)
    generation_prompt_version: str = DEFAULT_PROMPT_VERSION
    generation_cooldown_seconds: float = Field(default=10, ge=0, le=60)
    generation_secondary_provider: Literal["disabled", "ollama"] = "disabled"
    generation_secondary_base_url: str = ""
    generation_secondary_model: str = ""
    generation_secondary_timeout_seconds: float = Field(default=5, gt=0, le=60)
    tenant_a_feedback_reviewer_id: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_.-]{1,64}$")
    tenant_b_feedback_reviewer_id: str | None = Field(default=None, pattern=r"^[A-Za-z0-9_.-]{1,64}$")
    feedback_attestation_active_key: str | None = None
    feedback_attestation_keys: dict[str, SecretStr] = Field(default_factory=dict)
    feedback_reference_max_age_seconds: int = Field(default=86400, ge=1, le=2592000)
    feedback_example_retention_days: int | None = Field(default=None, ge=1, le=36500)
    feedback_governance_retention_days: int | None = Field(default=None, ge=1, le=36500)
    feedback_attestation_retention_days: int | None = Field(default=None, ge=1, le=36500)
    feedback_idempotency_retention_days: int | None = Field(default=None, ge=1, le=36500)
    feedback_backup_retention_days: int | None = Field(default=None, ge=1, le=36500)

    @model_validator(mode="after")
    def validate_model_configuration(self) -> "AuthSettings":
        if self.qdrant_url.strip() and self.qdrant_path.strip():
            raise ValueError("Configure either QDRANT_URL or QDRANT_PATH, not both.")
        explicit_provider = self.retrieval_embedding_provider is not None
        if not explicit_provider:
            if self.retrieval_embedding_model == OPENROUTER_EMBEDDING_MODEL:
                raise ValueError("Select RETRIEVAL_EMBEDDING_PROVIDER explicitly for the OpenRouter model identifier.")
            self.retrieval_embedding_provider = "ollama" if self.retrieval_embedding_model else "token_hash"
        if self.retrieval_embedding_timeout_seconds is None:
            self.retrieval_embedding_timeout_seconds = self.retrieval_vector_timeout_seconds
        if self.retrieval_embedding_provider == "token_hash":
            if self.retrieval_embedding_model or (
                explicit_provider and "retrieval_embedding_dimension" in self.model_fields_set
                and self.retrieval_embedding_dimension != 32
            ):
                raise ValueError("Token-hash embedding requires an empty model and dimension 32.")
            self.retrieval_embedding_dimension = 32
        elif self.retrieval_embedding_provider == "ollama":
            if not is_local_ollama_model(self.retrieval_embedding_model):
                raise ValueError("Ollama embeddings require a valid local model name.")
            local_ollama_endpoint(self.ollama_base_url, "/api/embed")
        else:
            if (
                self.retrieval_embedding_model != OPENROUTER_EMBEDDING_MODEL
                or self.retrieval_embedding_dimension != OPENROUTER_EMBEDDING_DIMENSION
            ):
                raise ValueError("OpenRouter embeddings require qwen/qwen3-embedding-8b and dimension 4096.")
            self._validate_cloud_key(self.openrouter_api_key, "OPENROUTER_API_KEY")

        if self.generation_provider == "groq":
            if self.generation_model != GROQ_GENERATION_MODEL:
                raise ValueError("Groq generation requires qwen/qwen3.8-27b.")
            self._validate_cloud_key(self.groq_api_key, "GROQ_API_KEY")
            if self.generation_timeout_seconds > self.generation_deadline_seconds:
                raise ValueError("Groq generation timeout must not exceed the generation deadline.")
            if self.generation_secondary_provider != "disabled":
                raise ValueError("Groq generation currently requires the secondary provider to be disabled.")
        elif self.generation_provider == "ollama":
            if not is_local_ollama_model(self.generation_model):
                raise ValueError("Ollama generation requires a valid local model name.")
            local_ollama_endpoint(self.ollama_base_url, "/api/generate")
        if self.generation_secondary_provider == "ollama":
            if self.generation_provider == "disabled":
                raise ValueError("A secondary generation provider requires a primary provider.")
            if not is_local_ollama_model(self.generation_secondary_model):
                raise ValueError("Secondary Ollama generation requires a valid local model name.")
            local_ollama_endpoint(self.generation_secondary_base_url, "/api/generate")
        return self

    @staticmethod
    def _validate_cloud_key(secret: SecretStr, setting: str) -> None:
        value = secret.get_secret_value()
        if not value or any(char.isspace() or ord(char) < 33 or ord(char) > 126 for char in value):
            raise ValueError(f"{setting} must contain a non-empty API key without whitespace.")


@dataclass(frozen=True)
class Caller:
    key_id: str
    product_id: str
    tenant_id: str
    role: str
    entity_ids: frozenset[str]
    classification: str
    feedback_reviewer_id: str | None = None


class KeyRegistry:
    def __init__(self, keys: dict[str, Caller]) -> None:
        self._entries = [
            (hashlib.sha256(raw_key.encode("utf-8")).digest(), caller) for raw_key, caller in keys.items()
        ]

    def authenticate(self, presented: str | None) -> Caller | None:
        if presented is None or presented.strip() == "":
            return None
        presented_digest = hashlib.sha256(presented.strip().encode("utf-8")).digest()
        found: Caller | None = None
        for expected, caller in self._entries:
            if hmac.compare_digest(presented_digest, expected):
                found = caller
        return found


def build_registry(
    tenant_a_api_key: str, tenant_b_api_key: str, *,
    tenant_a_reviewer_id: str | None = None, tenant_b_reviewer_id: str | None = None,
) -> KeyRegistry:
    tenant_a_api_key = tenant_a_api_key.strip()
    tenant_b_api_key = tenant_b_api_key.strip()
    if not tenant_a_api_key or not tenant_b_api_key:
        raise ValueError("demo API keys must not be blank")
    if tenant_a_api_key == tenant_b_api_key:
        raise ValueError("demo API keys must be distinct")
    return KeyRegistry(
        {
            tenant_a_api_key: Caller(
                key_id="tenant-a-demo",
                product_id="attendance_intelligence",
                tenant_id="tenant_a",
                role="hr_admin",
                entity_ids=frozenset({"ENT-ENG", "ENT-FIN", "ENT-HR", "ENT-FAC", "ENT-REC"}),
                classification="internal",
                feedback_reviewer_id=tenant_a_reviewer_id,
            ),
            tenant_b_api_key: Caller(
                key_id="tenant-b-demo",
                product_id="attendance_intelligence",
                tenant_id="tenant_b",
                role="hr_admin",
                entity_ids=frozenset({"ENT-SALES"}),
                classification="internal",
                feedback_reviewer_id=tenant_b_reviewer_id,
            ),
        }
    )


def default_registry(settings: AuthSettings | None = None) -> KeyRegistry:
    loaded = settings or AuthSettings()
    demo_keys = {"local-demo-tenant-a", "local-demo-tenant-b"}
    if (
        (loaded.tenant_a_feedback_reviewer_id and loaded.tenant_a_api_key.strip() in demo_keys)
        or (loaded.tenant_b_feedback_reviewer_id and loaded.tenant_b_api_key.strip() in demo_keys)
    ):
        raise ValueError("Feedback reviewers require non-demo API keys.")
    return build_registry(
        loaded.tenant_a_api_key, loaded.tenant_b_api_key,
        tenant_a_reviewer_id=loaded.tenant_a_feedback_reviewer_id,
        tenant_b_reviewer_id=loaded.tenant_b_feedback_reviewer_id,
    )
