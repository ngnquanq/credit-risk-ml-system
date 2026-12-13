"""Settings, read once from the environment."""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field

from validation.gate import Thresholds


def _float(name: str, default: float) -> float:
    return float(os.getenv(name, str(default)))


@dataclass(frozen=True)
class Settings:
    mlflow_model_name: str = "credit_risk_model"
    triton_model: str = "credit_risk"
    triton_url: str = "http://triton.model-serving.svc.cluster.local:8000"
    triton_device: str = "gpu"  # gpu | cpu, decides the instance_group kind in config.pbtxt
    s3_endpoint_url: str = "http://serving-minio.model-serving.svc.cluster.local:9000"
    models_bucket: str = "triton-models"
    bundles_bucket: str = "model-bundles"
    routing_namespace: str = "kserve"
    routing_configmap: str = "scoring-routing"
    interval_seconds: float = 15.0
    cooldown_seconds: float = 60.0  # a rejected target is not retried sooner than this
    parity_tolerance: float = 1e-5  # |p_triton - p_train|
    shap_tolerance: float = 1e-3  # |sum(treeshap row) - margin|, float32 sums of many terms
    load_timeout_seconds: float = 120.0
    request_timeout_seconds: float = 30.0
    batch_rows: int = 512
    strict_lineage: bool = False  # explicit lab gate; legacy versions remain usable when disabled
    validation_thresholds: dict = field(default_factory=dict)  # handed to the validation gate as it is
    workdir: str = "/tmp/promoter"
    heartbeat_path: str = "/tmp/promoter-heartbeat"

    @classmethod
    def from_env(cls) -> "Settings":
        device = os.getenv("TRITON_DEVICE", "gpu").lower()
        if device not in ("gpu", "cpu"):
            raise ValueError(f"TRITON_DEVICE must be gpu or cpu, got {device!r}")
        d = cls()
        try:
            validation_thresholds = json.loads(os.getenv("VALIDATION_THRESHOLDS", "{}"))
        except json.JSONDecodeError as exc:
            raise ValueError("VALIDATION_THRESHOLDS must be a JSON object") from exc
        if not isinstance(validation_thresholds, dict):
            raise ValueError("VALIDATION_THRESHOLDS must be a JSON object")
        lineage_enforcement = os.getenv("LINEAGE_ENFORCEMENT", "false").strip().lower()
        if lineage_enforcement not in ("true", "false"):
            raise ValueError("LINEAGE_ENFORCEMENT must be 'true' or 'false'")

        # The explicit settings override the JSON map, which in turn overrides defaults.
        direct_overrides = {
            "min_auc": "VALIDATION_MIN_AUC",
            "max_calibration_gap": "VALIDATION_MAX_CALIBRATION_GAP",
            "require_approval": "VALIDATION_REQUIRE_APPROVAL",
            "require_model_checks": "VALIDATION_REQUIRE_MODEL_CHECKS",
            "require_dual_key": "VALIDATION_REQUIRE_DUAL_KEY",
            "grandfathered_versions": "VALIDATION_GRANDFATHERED_VERSIONS",
            "max_auc_regression": "VALIDATION_MAX_AUC_REGRESSION",
        }
        for key, env_name in direct_overrides.items():
            if env_name in os.environ:
                raw = os.environ[env_name]
                if key == "grandfathered_versions":
                    validation_thresholds[key] = [v.strip() for v in raw.split(",") if v.strip()]
                elif key in ("require_approval", "require_model_checks", "require_dual_key"):
                    if raw.strip().lower() not in ("true", "false"):
                        raise ValueError(f"{env_name} must be 'true' or 'false'")
                    validation_thresholds[key] = raw.strip().lower() == "true"
                else:
                    try:
                        validation_thresholds[key] = float(raw)
                    except ValueError as exc:
                        raise ValueError(f"{env_name} must be a number") from exc
        try:
            validation_thresholds = vars(Thresholds.from_mapping(validation_thresholds))
        except (TypeError, ValueError) as exc:
            raise ValueError(f"Invalid validation threshold configuration: {exc}") from exc
        return cls(
            mlflow_model_name=os.getenv("MLFLOW_MODEL_NAME", d.mlflow_model_name),
            triton_model=os.getenv("TRITON_MODEL", d.triton_model),
            triton_url=os.getenv("TRITON_URL", d.triton_url).rstrip("/"),
            triton_device=device,
            s3_endpoint_url=os.getenv("SERVING_MINIO_URL", d.s3_endpoint_url),
            models_bucket=os.getenv("MODELS_BUCKET", d.models_bucket),
            bundles_bucket=os.getenv("BUNDLES_BUCKET", d.bundles_bucket),
            routing_namespace=os.getenv("ROUTING_NAMESPACE", d.routing_namespace),
            routing_configmap=os.getenv("ROUTING_CONFIGMAP", d.routing_configmap),
            interval_seconds=_float("RECONCILE_INTERVAL_SECONDS", d.interval_seconds),
            cooldown_seconds=_float("COOLDOWN_SECONDS", d.cooldown_seconds),
            parity_tolerance=_float("PARITY_TOLERANCE", d.parity_tolerance),
            shap_tolerance=_float("PARITY_SHAP_TOLERANCE", d.shap_tolerance),
            load_timeout_seconds=_float("LOAD_TIMEOUT_SECONDS", d.load_timeout_seconds),
            request_timeout_seconds=_float("REQUEST_TIMEOUT_SECONDS", d.request_timeout_seconds),
            batch_rows=int(os.getenv("PARITY_BATCH_ROWS", str(d.batch_rows))),
            strict_lineage=lineage_enforcement == "true",
            validation_thresholds=validation_thresholds,
            workdir=os.getenv("WORKDIR", d.workdir),
            heartbeat_path=os.getenv("HEARTBEAT_PATH", d.heartbeat_path),
        )
