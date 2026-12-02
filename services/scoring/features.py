"""Online features from Feast.

One ``FeatureStore`` is created for the life of the process. Feast names are lower-case
(``view:feature``); model columns are upper-case, so each bundle gets a map from Feast reference to
model column, resolved once against the live registry when the bundle loads.
"""

from __future__ import annotations

import os
import threading
from typing import Any, Mapping, Protocol

from scoring.bundles import Bundle, BundleRejected


class FeatureDataUnavailable(Exception):
    """No online feature values exist for this customer."""


class FeatureSource(Protocol):
    def resolve(self, bundle: Bundle) -> dict[str, str]: ...

    def fetch(self, columns_by_ref: Mapping[str, str], sk_id_curr: str) -> dict[str, Any]: ...


def _redis_connection_string(settings, env: Mapping[str, str]) -> str:
    """Host string, plus TLS and AUTH options only when set (same variables as the Feast containers).

    The password is written as ``${FEAST_REDIS_PASSWORD}``: Feast expands it from the environment, so the secret
    never lands in the file on disk.
    """
    parts = [str(settings.feast_redis_url)]
    if (env.get("FEAST_REDIS_SSL") or "").strip().lower() in ("1", "true", "yes", "on"):
        parts.append("ssl=true")
        if env.get("FEAST_REDIS_CA_CERTS"):
            parts.append(f"ssl_ca_certs={env['FEAST_REDIS_CA_CERTS']}")
    if env.get("FEAST_REDIS_PASSWORD"):
        parts.append("password=${FEAST_REDIS_PASSWORD}")
    return ",".join(parts)


def _feature_store_yaml(settings, env: Mapping[str, str] | None = None) -> str:
    connection = _redis_connection_string(settings, os.environ if env is None else env)
    return (
        f"project: {settings.feast_project}\n"
        f"registry: {settings.feast_registry_uri}\n"
        f"provider: {settings.feast_provider}\n"
        "online_store:\n"
        "  type: redis\n"
        f"  connection_string: {connection}\n"
        "entity_key_serialization_version: 2\n"
    )


def resolve_columns(metadata: Mapping[str, Any], required: list[str], available: Mapping[str, tuple[str, str]]) -> dict[str, str]:
    """Feast reference -> model column for every column in ``required``.

    ``available`` maps a lower-case feature name to ``(view, feast_name)``. Raises BundleRejected when
    a required feature is not in the registry: the model cannot be fed.
    """
    mapping = metadata.get("feature_mapping") or {}
    feast_key_of = {str(column).upper(): str(name).lower() for name, column in mapping.items()}
    columns: dict[str, str] = {}
    missing = []
    for column in required:
        feast_key = feast_key_of.get(column.upper(), column.lower())
        if feast_key not in available:
            missing.append(column)
            continue
        view, feast_name = available[feast_key]
        columns[f"{view}:{feast_name}"] = column
    if missing:
        raise BundleRejected("features_not_in_registry", ", ".join(missing[:10]))
    return columns


def map_values(result: Mapping[str, list], columns_by_ref: Mapping[str, str]) -> dict[str, Any]:
    """Feast ``to_dict()`` output -> {model column: value}. Strings stay strings; numbers become float."""
    out: dict[str, Any] = {}
    for ref, column in columns_by_ref.items():
        values = result.get(ref) or result.get(ref.split(":", 1)[-1])
        value = values[0] if values else None
        if value is None:
            out[column] = None
        elif isinstance(value, str):
            out[column] = value
        else:
            try:
                out[column] = float(value)
            except (TypeError, ValueError):
                out[column] = value
    return out


class FeastFeatureSource:
    def __init__(self, settings):
        self._settings = settings
        self._store: Any = None
        self._lock = threading.Lock()

    def start(self) -> None:
        self._get()

    def _repo_path(self) -> str:
        repo = self._settings.feast_repo_path
        if os.path.exists(os.path.join(repo, "feature_store.yaml")):
            return repo
        if not (self._settings.feast_registry_uri and self._settings.feast_redis_url):
            raise RuntimeError(
                "Feast is not configured: set SCORING_FEAST_REGISTRY_URI and SCORING_FEAST_REDIS_URL, "
                "or mount a feature_store.yaml at SCORING_FEAST_REPO_PATH"
            )
        os.makedirs(repo, exist_ok=True)
        with open(os.path.join(repo, "feature_store.yaml"), "w", encoding="utf-8") as handle:
            handle.write(_feature_store_yaml(self._settings))
        return repo

    def _get(self) -> Any:
        if self._store is None:
            with self._lock:
                if self._store is None:
                    from feast import FeatureStore  # imported here: only the running service needs it

                    self._store = FeatureStore(repo_path=self._repo_path())
        return self._store

    def resolve(self, bundle: Bundle) -> dict[str, str]:
        store = self._get()
        available: dict[str, tuple[str, str]] = {}
        views = list(store.list_stream_feature_views()) + list(store.list_feature_views())
        for view in views:
            for field in view.schema:
                available.setdefault(field.name.lower(), (view.name, field.name))
        columns = resolve_columns(bundle.feast_metadata, list(bundle.feature_order), available)
        # The bureau trade-line count rides on the same online read so the file segment needs no extra lookup. A registry
        # without it only means the segment is unknown (the thin-file rule then stays off).
        segment = available.get(str(self._settings.segment_feature).lower())
        if segment is not None:
            columns.setdefault(f"{segment[0]}:{segment[1]}", str(self._settings.segment_feature))
        return columns

    def fetch(self, columns_by_ref: Mapping[str, str], sk_id_curr: str) -> dict[str, Any]:
        refs = list(columns_by_ref)
        result = self._get().get_online_features(features=refs, entity_rows=[{"sk_id_curr": sk_id_curr}]).to_dict()
        values = map_values(result, columns_by_ref)
        if self._settings.require_customer_data and all(v is None for v in values.values()):
            raise FeatureDataUnavailable(f"no feature data for sk_id_curr={sk_id_curr}")
        return values


__all__ = ["FeastFeatureSource", "FeatureDataUnavailable", "FeatureSource", "map_values", "resolve_columns"]
