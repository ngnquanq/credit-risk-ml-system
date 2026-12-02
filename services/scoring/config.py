"""Scoring service configuration: environment variables with the SCORING_ prefix."""

from __future__ import annotations

from typing import Optional

from pydantic import ConfigDict, Field
from pydantic_settings import BaseSettings


class ScoringSettings(BaseSettings):
    model_config = ConfigDict(
        env_prefix="SCORING_",
        case_sensitive=False,
        extra="ignore",
        protected_namespaces=("settings_",),
    )

    # Decision bands on P(default) (E5): below approve_below -> approve, above reject_above -> reject,
    # otherwise manual review.
    approve_below: float = Field(default=0.25, description="P(default) below this is approved")
    reject_above: float = Field(default=0.35, description="P(default) above this is rejected")

    # Versioned cutoff policy (Siddiqi, ch. 12). The file wins over the two values above; outside dev the service
    # refuses to start when the file is missing or not signed off. In dev with no file the two values are used.
    environment: str = Field(default="dev", description="dev | test | staging | prod; only dev may run an unsigned policy")
    policy_file: str = Field(default="/app/policy/credit_policy.yaml", description="Signed cutoff policy (baked into the image)")

    # File rules (ADR-0024). Thin = fewer trade lines than thin_file_trades (Siddiqi, ch. 6, p. 106).
    thin_file_review: bool = Field(default=True, description="No-hit and thin bureau files go to manual review")
    thin_file_trades: int = Field(default=2, ge=1, description="Fewer trade lines than this is a thin file")
    coverage_floor: float = Field(default=0.6, ge=0.0, le=1.0, description="Below this share of model inputs present: review; 0 disables")
    segment_feature: str = Field(default="BUREAU_TOTAL_COUNT", description="Online feature with the bureau trade-line count")

    # Name reported in the decision event's `model` field.
    model_name: str = Field(default="credit_risk_model")

    # Routing: the ConfigMap `scoring-routing` mounted as a file. The promoter is the only writer.
    routing_path: str = Field(default="/etc/scoring/routing/routing.json")
    routing_poll_seconds: float = Field(default=5.0, description="How often the routing file is checked")

    # Model bundles (bucket `model-bundles`, read-only credentials).
    bundle_endpoint_url: str = Field(default="http://serving-minio.model-serving.svc.cluster.local:9000")
    bundle_bucket: str = Field(default="model-bundles")
    bundle_prefix: str = Field(default="credit_risk", description="Bundles live at <prefix>/<version>/")
    bundle_access_key_id: Optional[str] = Field(default=None)
    bundle_secret_access_key: Optional[str] = Field(default=None)
    bundle_region: str = Field(default="us-east-1")
    bundle_retry_seconds: float = Field(default=30.0, description="Wait before retrying a bundle that failed to load")

    # Triton (gRPC). Versions are always named explicitly.
    triton_url: str = Field(default="triton.model-serving.svc.cluster.local:8001")
    triton_model: str = Field(default="credit_risk")
    triton_timeout_ms: int = Field(default=300, description="Champion request deadline")
    shadow_timeout_ms: int = Field(default=300, description="Challenger (shadow) request deadline")

    # Explanations (E14)
    explain_enabled: bool = Field(default=True)
    max_reason_codes: int = Field(default=4)
    additivity_tolerance: float = Field(default=1e-3)

    # Feast online features. A feature_store.yaml is written from these when no repo file exists.
    feast_repo_path: str = Field(default="/tmp/feast-repo")
    feast_project: str = Field(default="hc")
    feast_provider: str = Field(default="local")
    feast_registry_uri: Optional[str] = Field(default=None, description="e.g. s3://feast-registry/feature_repo/registry.db")
    feast_redis_url: Optional[str] = Field(default=None, description="e.g. feast-redis:6379")
    require_customer_data: bool = Field(default=True, description="No feature values at all means unavailable")

    log_level: str = Field(default="INFO")
    log_format: str = Field(default="json")


settings = ScoringSettings()
