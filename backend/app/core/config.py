"""Typed configuration; never expose validation inputs or configuration dumps."""

from pathlib import Path
from typing import Literal

from dotenv.parser import parse_stream
from pydantic import Field, SecretStr, ValidationError, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from pydantic_settings.exceptions import SettingsError

PROJECT_ROOT = Path(__file__).resolve().parents[3]


class ConfigurationError(RuntimeError):
    """A safe error containing field names only."""


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        extra="ignore",
        case_sensitive=False,
        hide_input_in_errors=True,
        env_file_encoding="utf-8-sig",
    )

    app_env: Literal["development", "dev", "test", "staging", "production", "prod"] = "development"
    service_name: str = Field(default="jwm-api", pattern=r"^[a-zA-Z0-9_-]{1,64}$")
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"
    log_dir: Path = PROJECT_ROOT / "logs"
    log_max_bytes: int = Field(default=10 * 1024 * 1024, ge=1024)
    log_backup_count: int = Field(default=14, ge=1, le=365)

    postgres_host: str | None = None
    postgres_port: int = Field(default=5432, ge=1, le=65535)
    postgres_db: str | None = None
    postgres_user: str | None = None
    postgres_password: SecretStr | None = None
    postgres_schema: str = Field(default="jwm", pattern=r"^[a-z][a-z0-9_]{0,62}$")
    postgres_ssl: Literal["disable", "require", "verify-full"] = "require"
    postgres_migration_user: str | None = None
    postgres_migration_password: SecretStr | None = None
    database_enabled: bool = False
    postgres_admin_url: str | None = None
    redis_admin_url: str | None = None
    milvus_admin_url: str | None = None
    minio_console_url: str | None = None
    access_token_minutes: int = Field(default=15, ge=1, le=60)
    refresh_token_days: int = Field(default=7, ge=1, le=30)
    login_attempt_limit: int = Field(default=10, ge=1, le=100)
    redis_host: str | None = None
    redis_port: int = Field(default=6379, ge=1, le=65535)
    redis_password: SecretStr | None = None
    minio_endpoint: str | None = None
    minio_access_key: SecretStr | None = None
    minio_secret_key: SecretStr | None = None
    minio_secure: bool = True
    minio_bucket: str | None = None
    storage_enabled: bool = False
    upload_max_bytes: int = Field(default=20 * 1024 * 1024, ge=1024, le=100 * 1024 * 1024)
    document_max_extracted_chars: int = Field(default=2_000_000, ge=1000)
    chunk_size: int = Field(default=1600, ge=200, le=8000)
    chunk_overlap: int = Field(default=150, ge=0, le=199)
    ingestion_max_attempts: int = Field(default=3, ge=1, le=10)
    ingestion_lease_seconds: int = Field(default=600, ge=30, le=3600)
    redis_queue_db: int = Field(default=3, ge=0, le=15)
    redis_queue_name: str = Field(default="jwm-ingestion", pattern=r"^[a-zA-Z0-9_-]{1,64}$")
    milvus_uri: str | None = None
    milvus_db: str | None = None
    milvus_user: str | None = None
    milvus_password: SecretStr | None = None
    embedding_url: str | None = None
    embedding_port: int | None = Field(default=None, ge=1, le=65535)
    embedding_model: str | None = None
    embedding_dimension: int | None = Field(default=None, gt=0)
    embedding_region: str = "cn"
    embedding_max_classification: int = Field(default=3, ge=0, le=3)
    milvus_collection: str = Field(
        default="jwm_chunks_hybrid_v2", pattern=r"^[a-zA-Z][a-zA-Z0-9_]{0,99}$"
    )
    deepseek_base_url: str | None = None
    deepseek_model: str | None = None
    deepseek_api_key: SecretStr | None = None
    dashscope_workspace_id: str | None = None
    dashscope_compatible_mode_base: str | None = None
    dashscope_base_url: str | None = None
    dashscope_compatible_api_base: str | None = None
    dashscope_region: str | None = None
    dashscope_api_key: SecretStr | None = None
    rerank_model: str | None = None
    external_processing_enabled: bool = False
    demo_mode: bool = False
    audit_encryption_key: SecretStr | None = None
    search_candidate_limit: int = Field(default=80, ge=10, le=300)
    search_context_limit: int = Field(default=8, ge=1, le=12)
    rag_model_timeout: int = Field(default=45, ge=5, le=120)
    rag_max_answer_tokens: int = Field(default=1600, ge=100, le=4000)
    rerank_api_url: str | None = None
    jwt_secret: SecretStr = Field(min_length=32)
    jwt_issuer: str = "jwm"
    jwt_audience: str = "jwm-api"
    jwt_algorithm: Literal["HS256"] = "HS256"
    keycloak_base_url: str | None = None
    keycloak_realm: str | None = None
    keycloak_client_id: str | None = None
    keycloak_client_secret: SecretStr | None = None
    langfuse_host: str | None = None
    langfuse_public_key: SecretStr | None = None
    langfuse_secret_key: SecretStr | None = None
    otel_endpoint: str | None = None
    prometheus_url: str | None = None
    grafana_url: str | None = None
    loki_url: str | None = None
    tempo_url: str | None = None
    uptime_kuma_url: str | None = None

    @field_validator("log_dir")
    @classmethod
    def resolve_log_dir(cls, value: Path) -> Path:
        return (PROJECT_ROOT / value).resolve() if not value.is_absolute() else value

    @property
    def is_production(self) -> bool:
        return self.app_env in {"production", "prod", "staging"}

    def secret_values(self) -> tuple[str, ...]:
        return tuple(
            value.get_secret_value()
            for value in self.__dict__.values()
            if isinstance(value, SecretStr) and value.get_secret_value()
        )


def check_env_file(path: Path) -> None:
    """Reject malformed lines and conflicting duplicates without printing values."""
    seen: dict[str, str | None] = {}
    with path.open(encoding="utf-8-sig") as stream:
        for binding in parse_stream(stream):
            if binding.error:
                raise ConfigurationError(f"Invalid .env syntax at line {binding.original.line}")
            if binding.key is not None:
                key = binding.key.upper()
                if key in seen and seen[key] != binding.value:
                    raise ConfigurationError(f"Conflicting duplicate setting: {key}")
                seen[key] = binding.value


def load_settings(env_file: Path | None = PROJECT_ROOT / ".env") -> Settings:
    """OS environment overrides the repository-root dotenv; None disables dotenv."""
    try:
        if env_file is not None and env_file.exists():
            check_env_file(env_file)
        return Settings(_env_file=env_file)
    except ValidationError as exc:
        fields = sorted({str(error["loc"][0]).upper() for error in exc.errors()})
        raise ConfigurationError("Invalid or missing settings: " + ", ".join(fields)) from None
    except SettingsError:
        raise ConfigurationError("Unable to parse settings; check configuration types") from None
    except (OSError, UnicodeError):
        raise ConfigurationError("Unable to read configuration file") from None
