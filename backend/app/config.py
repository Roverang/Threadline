from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app import crypto


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore", env_ignore_empty=True)

    database_url: str
    # No default: the API must not start with a guessable signing key.
    jwt_secret: SecretStr = Field(min_length=32)
    # Origin users see in the browser. The frontend proxies /api/* to this service, so
    # cookies and OAuth callbacks belong to this origin, not to the backend's own host.
    public_url: str = "http://localhost:3000"

    access_token_minutes: int = Field(default=15, ge=1, le=60)
    session_days: int = Field(default=30, ge=1, le=90)

    # Verification, password reset and invitation messages: see app.mail.
    email_backend: Literal["console", "memory", "smtp"] = "console"
    email_from: str = "Threadline <no-reply@localhost>"
    smtp_host: str | None = None
    smtp_port: int = Field(default=587, ge=1, le=65535)
    smtp_security: Literal["starttls", "tls", "none"] = "starttls"
    smtp_username: str | None = None
    smtp_password: SecretStr | None = None

    # Sign-in attempts, successful or not. The per-network limits assume that the visitor's
    # address is known: see client_ip_header.
    logins_per_account_and_network: int = Field(default=10, ge=1)  # per 15 minutes
    logins_per_network: int = Field(default=100, ge=1)  # per 15 minutes
    logins_per_account_per_hour: int = Field(default=100, ge=1)  # from all networks together
    registrations_per_hour: int = Field(default=20, ge=1)  # per network

    # Uploads are read by both the API and the worker, so both need the same storage settings.
    storage_backend: Literal["local", "s3"] = "local"
    storage_dir: Path = Path(".data/uploads")
    s3_bucket: str | None = None
    s3_endpoint_url: str | None = None  # for S3-compatible providers other than AWS
    s3_region: str | None = None
    s3_access_key_id: str | None = None  # omit both keys to use the ambient AWS credentials
    s3_secret_access_key: SecretStr | None = None
    max_upload_mb: int = Field(default=25, ge=1, le=200)
    temp_dir: Path | None = None  # system default when unset

    redis_url: str | None = None
    # Runs ingestion inside the upload request. For development without Redis only.
    tasks_eager: bool = False
    task_retry_seconds: int = Field(default=10, ge=1)

    # Changing the provider, model or dimensions requires re-indexing: python -m app.reindex
    embedding_provider: Literal["gemini", "mock"] = "gemini"
    embedding_model: str = "gemini-embedding-2"
    embedding_dimensions: int = Field(default=768, ge=128, le=3072)
    gemini_api_key: SecretStr | None = None
    # Answers use the same provider as embeddings unless set.
    generation_provider: Literal["gemini", "mock"] | None = None
    generation_model: str = "gemini-3.5-flash-lite"
    # Passages less similar to the question are ignored. Each embedder has its own default.
    relevance_threshold: float | None = Field(default=None, ge=-1, le=1)
    # Upper bound, estimated, for the passages and conversation sent with one question.
    answer_context_tokens: int = Field(default=6000, ge=1000, le=100_000)

    # Per user, across all workspaces
    answers_per_minute: int = Field(default=6, ge=1)
    answers_per_day: int = Field(default=100, ge=1)
    searches_per_minute: int = Field(default=30, ge=1)

    # Read-only public demonstration with sample documents: see app.demo. The limits above then
    # apply per network address, and these to all visitors together.
    demo_mode: bool = False
    demo_answers_per_day: int = Field(default=300, ge=1)
    demo_searches_per_day: int = Field(default=1000, ge=1)
    demo_requests_per_minute: int = Field(default=120, ge=1)  # per address, of any kind
    # Header in which the hosting platform states the visitor's address. Set it only if the
    # platform overwrites what visitors send, or they can evade limits by inventing addresses.
    client_ip_header: str | None = None

    # The upper bound keeps a chunk within the input limit of every Gemini embedding model.
    chunk_characters: int = Field(default=1500, ge=200, le=2000)
    chunk_overlap: int = Field(default=200, ge=0)

    google_client_id: str | None = None
    google_client_secret: SecretStr | None = None

    # External sources: see app.connectors. A source is offered once its client id and secret
    # are set. Their credentials are stored encrypted with these keys (comma separated, newest
    # first), which must be kept outside the database and Git.
    connector_encryption_keys: SecretStr | None = None
    google_drive_client_id: str | None = None
    google_drive_client_secret: SecretStr | None = None
    slack_client_id: str | None = None
    slack_client_secret: SecretStr | None = None
    notion_client_id: str | None = None
    notion_client_secret: SecretStr | None = None
    connector_sync_minutes: int = Field(default=60, ge=5)
    # Imported documents are hidden if the source has not confirmed who may read them for this
    # long.
    connector_max_staleness_hours: int = Field(default=24, ge=1)
    connector_max_items: int = Field(default=2000, ge=1)  # documents per connection
    slack_history_days: int = Field(default=90, ge=1, le=3650)

    @field_validator("database_url")
    @classmethod
    def use_psycopg_driver(cls, value: str) -> str:
        """Hosted providers hand out postgres:// URLs; SQLAlchemy needs the driver named."""
        for prefix in ("postgres://", "postgresql://"):
            if value.startswith(prefix):
                return "postgresql+psycopg://" + value.removeprefix(prefix)
        return value

    @field_validator("public_url")
    @classmethod
    def strip_trailing_slash(cls, value: str) -> str:
        return value.rstrip("/")

    @model_validator(mode="after")
    def google_settings_go_together(self) -> "Settings":
        if (self.google_client_id is None) != (self.google_client_secret is None):
            raise ValueError("set both GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET, or neither")
        return self

    @model_validator(mode="after")
    def connectors_are_configured(self) -> "Settings":
        configured = False
        for name in ("google_drive", "slack", "notion"):
            client, secret = (getattr(self, f"{name}_client_{part}") for part in ("id", "secret"))
            if (client is None) != (secret is None):
                prefix = name.upper()
                raise ValueError(f"set both {prefix}_CLIENT_ID and _CLIENT_SECRET, or neither")
            configured |= client is not None
        if configured and self.connector_encryption_keys is None:
            raise ValueError("set CONNECTOR_ENCRYPTION_KEYS to store connector credentials")
        if self.connector_encryption_keys is not None:
            crypto.cipher(self.connector_encryption_keys.get_secret_value())  # fail at startup
        if self.connector_max_staleness_hours * 60 <= self.connector_sync_minutes:
            raise ValueError("CONNECTOR_MAX_STALENESS_HOURS must exceed the sync interval")
        return self

    @model_validator(mode="after")
    def ingestion_is_configured(self) -> "Settings":
        if not self.redis_url and not self.tasks_eager:
            raise ValueError("set REDIS_URL, or TASKS_EAGER=true for development without Redis")
        if self.demo_mode and self.tasks_eager:
            raise ValueError("DEMO_MODE needs REDIS_URL and TASKS_EAGER=false to count its limits")
        if self.storage_backend == "s3" and not self.s3_bucket:
            raise ValueError("S3_BUCKET is required when STORAGE_BACKEND=s3")
        if (self.s3_access_key_id is None) != (self.s3_secret_access_key is None):
            raise ValueError("set both S3_ACCESS_KEY_ID and S3_SECRET_ACCESS_KEY, or neither")
        return self

    @model_validator(mode="after")
    def search_is_configured(self) -> "Settings":
        providers = (self.embedding_provider, self.generation_provider)
        if "gemini" in providers and self.gemini_api_key is None:
            raise ValueError(
                "set GEMINI_API_KEY, or use the mock providers for development without one"
            )
        if self.chunk_overlap >= self.chunk_characters / 2:
            raise ValueError("CHUNK_OVERLAP must be less than half of CHUNK_CHARACTERS")
        return self

    @model_validator(mode="after")
    def email_is_configured(self) -> "Settings":
        # The demonstration sends no email.
        if self.email_backend == "console" and self.secure_cookies and not self.demo_mode:
            raise ValueError(
                "set EMAIL_BACKEND=smtp: the console backend writes account links to the log"
            )
        if self.email_backend == "smtp" and not self.smtp_host:
            raise ValueError("SMTP_HOST is required when EMAIL_BACKEND=smtp")
        if (self.smtp_username is None) != (self.smtp_password is None):
            raise ValueError("set both SMTP_USERNAME and SMTP_PASSWORD, or neither")
        if self.smtp_username and self.smtp_security == "none":
            raise ValueError("SMTP_SECURITY=none would send the SMTP password unencrypted")
        return self

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_mb * 1024 * 1024

    @property
    def google_enabled(self) -> bool:
        return self.google_client_id is not None

    @property
    def secure_cookies(self) -> bool:
        return self.public_url.startswith("https://")


@lru_cache
def get_settings() -> Settings:
    return Settings()
