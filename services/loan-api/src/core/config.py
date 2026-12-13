import os
from pathlib import Path

from loguru import logger
from pydantic import AliasChoices, Field, ConfigDict, computed_field, model_validator, SecretStr
from pydantic_settings import BaseSettings
from typing import Literal, Optional

# Settings that hold key material. Each can be given as a file (APP_<NAME>_FILE, a read-only Secret volume, mode 0400,
# never visible in `kubectl describe pod` or /proc/<pid>/environ) or, as a dev fallback, as the environment variable.
FILE_SECRET_FIELDS = ("pii_keks", "pii_hmac_key", "pii_legacy_keks")


def read_secret_file(path: str) -> str:
    """Read one secret file; a trailing newline is not part of the value. Never logs the content."""
    try:
        value = Path(path).read_text().strip("\r\n")
    except OSError as exc:
        raise RuntimeError(f"secret file {path} cannot be read ({type(exc).__name__})") from None
    if not value:
        raise RuntimeError(f"secret file {path} is empty")
    return value


class Settings(BaseSettings):
    """Application settings with environment variable support."""

    model_config = ConfigDict(extra="ignore", env_file=".env", env_prefix="APP_", case_sensitive=False)

    # Application
    app_name: str = Field(default="Home Credit Loan API", description="Application name")
    app_version: str = Field(default="1.0.0", description="Application version")
    debug: bool = Field(default=False, description="Debug mode")

    # Refuse to start when a table or column the code declares is missing (a migration was not applied).
    # Off by default: the reduced local demo schema (scripts/local/initdb) lacks later migrations.
    schema_check_strict: bool = Field(default=False, description="Fail startup when the database schema is behind the code")

    # Manual review lease protocol is opt-in, enabled only in lab until rollout is approved.
    review_leases_enabled: bool = Field(default=False, description="Enable exclusive 15-minute review leases")

    # Overrides of an automated decision by a senior underwriter (ADR-0025).
    override_lowside_floor: float = Field(
        default=0.45, ge=0, le=1,
        description="Hard floor for a low-side override: an automated reject may be reversed to approve only at or below "
        "this probability of default",
    )
    override_four_eyes: bool = Field(
        default=False, description="Require independent approval before recording an override"
    )

    # API Configuration
    api_host: str = Field(default="0.0.0.0", description="API host")
    api_port: int = Field(default=8000, description="API port")

    # Database configuration (variable names match .env.example)
    ops_db_host: str = Field(default="ops-postgres", description="PostgreSQL host", alias="OPS_DB_HOST")
    ops_db_port: int = Field(default=5432, description="PostgreSQL port", alias="OPS_DB_PORT")
    ops_db_user: str = Field(default="ops_admin", description="PostgreSQL user", alias="OPS_DB_USER")
    ops_db_password: Optional[SecretStr] = Field(default=None, description="PostgreSQL password", alias="OPS_DB_PASSWORD")
    ops_db_name: str = Field(default="operations", description="PostgreSQL database name", alias="OPS_DB_NAME")
    ops_db_sslmode: Literal["disable", "require", "verify-full"] = Field(
        default="disable",
        description="TLS to PostgreSQL (operations and audit databases): disable, require or verify-full",
        validation_alias=AliasChoices("OPS_DB_SSLMODE", "APP_OPS_DB_SSLMODE"),
    )
    ops_db_sslrootcert: Optional[str] = Field(
        default=None,
        description="CA file for verify-full (empty = system store)",
        validation_alias=AliasChoices("OPS_DB_SSLROOTCERT", "APP_OPS_DB_SSLROOTCERT"),
    )

    @computed_field
    @property
    def database_url(self) -> str:
        """Construct database URL from individual components."""
        password = self.ops_db_password.get_secret_value() if self.ops_db_password else ""
        return f"postgresql+asyncpg://{self.ops_db_user}:{password}@{self.ops_db_host}:{self.ops_db_port}/{self.ops_db_name}"
    # Connection budget: PostgreSQL allows 100 connections and the HPA runs up to 6 replicas. One replica holds at most
    # 10 (pool + overflow) plus 5 for the audit database, 6 x 15 = 90 in the worst case, and a replica needs about one
    # connection on average at 50 requests/s. The old 30 + 15 per replica could exhaust the server under a burst.
    database_pool_size: int = Field(default=5, description="Database connection pool size")
    database_max_overflow: int = Field(default=5, description="Database max overflow connections")
    database_pool_timeout: float = Field(
        default=5.0, description="Seconds to wait for a free connection before the request fails with 503 (was 30)"
    )
    max_in_flight: int = Field(
        default=100, description="Requests in progress per replica above which new ones get 429 with Retry-After (0 = off)"
    )
    audit_pool_size: int = Field(default=3, description="Audit database connection pool size")
    audit_max_overflow: int = Field(default=2, description="Audit database max overflow connections")

    # ClickHouse configuration (used for bureau and/or DWH)
    clickhouse_host: str = Field(default="localhost", description="ClickHouse host")
    clickhouse_port: int = Field(default=8123, description="ClickHouse HTTP port")
    clickhouse_user: str = Field(default="default", description="ClickHouse user")
    clickhouse_password: Optional[SecretStr] = Field(default=None, description="ClickHouse password")

    # Logical database for external/bureau data inside ClickHouse
    clickhouse_db_external: str = Field(default="application_external", description="ClickHouse database for external/bureau data")
    # Logical database for internal/company DWH mart inside ClickHouse
    clickhouse_db_dwh: str = Field(default="application_mart", description="ClickHouse database for internal DWH mart")

    # Kafka configuration for streaming pipeline
    kafka_bootstrap_servers: str = Field(
        default="localhost:9092",
        description="Kafka bootstrap servers",
        validation_alias=AliasChoices("KAFKA_BOOTSTRAP_SERVERS", "APP_KAFKA_BOOTSTRAP_SERVERS"),
    )

    # Topic for submitting loan applications (Source of Truth for DWH and Scoring)
    kafka_application_topic: str = Field(
        default="hc.applications.public.loan_applications",
        description="Kafka topic for new loan applications"
    )

    # Logging
    log_level: str = Field(default="INFO", description="Log level")
    log_format: str = Field(default="json", description="Log format: json or text")

    # CORS Settings
    cors_origins: list[str] = Field(
        default=["http://localhost:3000", "http://localhost:8080"],
        description="CORS allowed origins"
    )

    # Identity (E11): Keycloak realms whose tokens the API accepts
    oidc_issuers: str = Field(
        default="",
        description="Comma-separated issuer URLs, e.g. https://auth.credit.local/realms/staff,https://auth.credit.local/realms/customers",
    )
    oidc_audience: str = Field(default="credit-api", description="Required audience in access tokens")
    oidc_jwks_ttl_seconds: int = Field(default=300, description="How long signing keys are cached")
    oidc_staff_required_acr: str = Field(
        default="mfa", description="acr claim required on staff-realm tokens (empty disables the check)"
    )

    @property
    def oidc_issuer_list(self) -> list[str]:
        return [i.strip().rstrip("/") for i in self.oidc_issuers.split(",") if i.strip()]

    # Audit trail (E13): separate database; empty = structured log only
    audit_database_url: Optional[SecretStr] = Field(
        default=None, description="postgresql+asyncpg://audit_writer:...@host:5432/audit"
    )
    audit_reader_database_url: Optional[SecretStr] = Field(
        default=None, description="postgresql+asyncpg://audit_reader:...@host:5432/audit (auditor trace)"
    )

    # External calls made while serving a request (E15): fail fast instead of hanging
    profile_timeout_seconds: float = Field(default=3.0, description="Timeout for the warehouse customer profile")

    # MinIO / S3-compatible object storage
    minio_endpoint: str = Field(default="minio-server:9000", description="MinIO endpoint host:port", alias="MINIO_ENDPOINT")
    # `make k8s-secrets` writes MINIO_*; .env.example uses APP_MINIO_*. Both are read.
    minio_access_key: Optional[SecretStr] = Field(
        default=None, description="MinIO access key",
        validation_alias=AliasChoices("MINIO_ACCESS_KEY", "APP_MINIO_ACCESS_KEY"),
    )
    minio_secret_key: Optional[SecretStr] = Field(
        default=None, description="MinIO secret key",
        validation_alias=AliasChoices("MINIO_SECRET_KEY", "APP_MINIO_SECRET_KEY"),
    )
    minio_secure: bool = Field(default=False, description="Use HTTPS for MinIO")
    minio_bucket: str = Field(default="loan-documents", description="MinIO bucket for documents")
    minio_presigned_expiry_minutes: int = Field(
        default=10, description="Expiry for presigned upload policies in minutes"
    )
    minio_region: str = Field(default="us-east-1", description="Bucket region (avoids a lookup call when signing)")
    minio_public_url: Optional[str] = Field(
        default=None,
        description="Origin browsers upload to, e.g. https://docs.credit.local (default: the endpoint). "
        "POST policies do not sign the host, so the internal endpoint can sign for the public one.",
    )
    upload_max_bytes: int = Field(default=10 * 1024 * 1024, description="Largest document a browser may upload")

    # Applicant personal data (ADR-0014): field encryption keyring and the lookup HMAC key.
    # Keyring format: "k2:<base64 32 bytes>,k1:<...>" (first = active). Required outside debug mode.
    pii_keks: Optional[SecretStr] = Field(default=None, description="Key-encryption keys for applicant data")
    pii_hmac_key: Optional[SecretStr] = Field(
        default=None,
        description="Base64 key (>= 32 bytes) for citizen-id lookup, or a keyring 'h2:<b64>,h1:<b64>' "
        "(first computes new values, all are tried on lookup; 'h1' is the unversioned legacy form)",
    )
    pii_legacy_keks: Optional[SecretStr] = Field(
        default=None,
        description="Local KEK keyring that stays readable when APP_PII_KEY_PROVIDER=kms (default: APP_PII_KEKS). "
        "Remove an id once scripts/ops/rewrap_pii.py reports zero tokens on it.",
    )
    # Where the data keys are wrapped: "local" (APP_PII_KEKS keyring) or "kms" (APP_PII_KMS_KEYS).
    pii_key_provider: Literal["local", "kms"] = Field(default="local", description="PII data-key wrapper: local or kms")
    pii_kms_keys: Optional[str] = Field(
        default=None,
        description="'kms2:alias/pii-v2,kms1:<key id or ARN>': short alias stored per row -> KMS key; first is active. "
        "Config, not a secret (an alias or key id grants nothing without IAM).",
    )
    # AWS endpoint (AWS_ENDPOINT_URL) and CA (AWS_CA_BUNDLE) are read by boto3 itself; unset = real AWS.
    aws_region: str = Field(
        default="us-east-1", description="AWS region for KMS",
        validation_alias=AliasChoices("AWS_REGION", "AWS_DEFAULT_REGION", "APP_AWS_REGION"),
    )

    @model_validator(mode="after")
    def _load_secret_files(self) -> "Settings":
        """APP_<NAME>_FILE wins over APP_<NAME>; the plain variable is the dev fallback and logs a warning."""
        for name in FILE_SECRET_FIELDS:
            env_name = f"APP_{name.upper()}"
            file_path = os.environ.get(f"{env_name}_FILE", "").strip()
            if file_path:
                setattr(self, name, SecretStr(read_secret_file(file_path)))
            elif getattr(self, name) is not None and os.environ.get(env_name):
                logger.warning(
                    "{name} is set as an environment variable (dev fallback); production reads {name}_FILE from a "
                    "read-only Secret volume", name=env_name,
                )
        return self


# Global settings instance
settings = Settings()
