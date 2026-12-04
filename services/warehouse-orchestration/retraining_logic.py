"""Fail-closed gates for score-drift-triggered candidate retraining."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import math
import re
from datetime import datetime, timezone
from typing import Any, Iterable, Mapping

MIN_EVENTS = 100
PSI_THRESHOLD = 0.25
MIN_WINDOW_SEPARATION_SECONDS = 24 * 60 * 60
MAX_SIGNAL_AGE_SECONDS = 72 * 60 * 60
MAX_PUBLISHED_SNAPSHOT_AGE_SECONDS = 14 * 24 * 60 * 60
FEATURE_SETS = {
    "legacy-v1": (
        "EXT_SOURCE_3", "EXT_SOURCE_2", "EXT_SOURCE_1", "DAYS_BIRTH", "AMT_GOODS_PRICE",
        "AMT_CREDIT", "AMT_ANNUITY", "DAYS_EMPLOYED", "CODE_GENDER", "BUREAU_DEBT_TO_CREDIT_RATIO",
        "BUREAU_ACTIVE_CREDIT_SUM", "NAME_EDUCATION_TYPE", "POS_MEAN_CONTRACT_LENGTH", "PREV_ANNUITY_MEAN",
        "PREV_GOODS_TO_CREDIT_RATIO", "NAME_FAMILY_STATUS", "POS_LATEST_MONTH", "ORGANIZATION_TYPE",
        "BUREAU_AMT_MAX_OVERDUE_EVER", "POS_TOTAL_MONTHS_OBSERVED", "AMT_INCOME_TOTAL", "PREV_REFUSAL_RATE",
        "NAME_INCOME_TYPE", "CNT_CHILDREN",
    ),
    "v2-no-gender": (
        "EXT_SOURCE_3", "EXT_SOURCE_2", "EXT_SOURCE_1", "DAYS_BIRTH", "AMT_GOODS_PRICE", "AMT_CREDIT",
        "AMT_ANNUITY", "DAYS_EMPLOYED", "BUREAU_DEBT_TO_CREDIT_RATIO", "BUREAU_ACTIVE_CREDIT_SUM",
        "NAME_EDUCATION_TYPE", "POS_MEAN_CONTRACT_LENGTH", "PREV_ANNUITY_MEAN", "PREV_GOODS_TO_CREDIT_RATIO",
        "NAME_FAMILY_STATUS", "POS_LATEST_MONTH", "ORGANIZATION_TYPE", "BUREAU_AMT_MAX_OVERDUE_EVER",
        "POS_TOTAL_MONTHS_OBSERVED", "AMT_INCOME_TOTAL", "PREV_REFUSAL_RATE", "NAME_INCOME_TYPE", "CNT_CHILDREN",
    ),
}
FEATURE_SET_SHA256 = {
    "legacy-v1": "18c31e114448c468bee7bb6606c76b43a2025cf0951b020c236cc32095629d52",
    "v2-no-gender": "3588abb0743bd500ce9eab34b0816cbde153dc4fe34f19665932078a4cfcd773",
}
NUMERIC_FEATURES = frozenset({
    "EXT_SOURCE_1", "EXT_SOURCE_2", "EXT_SOURCE_3", "DAYS_BIRTH", "AMT_GOODS_PRICE", "AMT_CREDIT",
    "AMT_ANNUITY", "DAYS_EMPLOYED", "BUREAU_DEBT_TO_CREDIT_RATIO", "BUREAU_ACTIVE_CREDIT_SUM",
    "POS_MEAN_CONTRACT_LENGTH", "PREV_ANNUITY_MEAN", "PREV_GOODS_TO_CREDIT_RATIO", "POS_LATEST_MONTH",
    "BUREAU_AMT_MAX_OVERDUE_EVER", "POS_TOTAL_MONTHS_OBSERVED", "AMT_INCOME_TOTAL", "PREV_REFUSAL_RATE",
    "CNT_CHILDREN",
})


def validate_drift_signal(conf: Mapping[str, Any]) -> str:
    """Require a firing score-shift alert for a concrete model version."""
    if conf.get("status") != "firing":
        raise ValueError("only firing Alertmanager notifications may trigger evaluation")
    alerts = conf.get("alerts")
    if not isinstance(alerts, list) or not alerts:
        raise ValueError("Alertmanager payload must contain alerts")
    versions = set()
    matched = False
    for alert in alerts:
        if not isinstance(alert, Mapping):
            continue
        labels = alert.get("labels") or {}
        if labels.get("alertname") != "CreditRiskScoreDrift":
            continue
        if alert.get("status", "firing") != "firing":
            continue
        version = labels.get("model_version")
        if not isinstance(version, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", version):
            raise ValueError("drift alert has an invalid model_version")
        versions.add(version)
        matched = True
    if not matched or len(versions) != 1:
        raise ValueError("payload must contain a single firing CreditRiskScoreDrift model version")
    return versions.pop()


def confirmed_drift_windows(
    score_samples: Iterable[tuple[float, float]],
    event_samples: Iterable[tuple[float, float]],
    *,
    now: float,
    min_events: int = MIN_EVENTS,
    psi_threshold: float = PSI_THRESHOLD,
) -> list[tuple[float, float]]:
    """Return two fresh, distinct samples with enough traffic and PSI at threshold."""
    events_by_time = {float(ts): float(value) for ts, value in event_samples}
    eligible = []
    for timestamp, psi in score_samples:
        timestamp, psi = float(timestamp), float(psi)
        count = events_by_time.get(timestamp)
        if not (math.isfinite(timestamp) and math.isfinite(psi) and count is not None and math.isfinite(count)):
            continue
        age = now - timestamp
        if 0 <= age <= MAX_SIGNAL_AGE_SECONDS and count >= min_events and psi >= psi_threshold:
            eligible.append((timestamp, psi))
    eligible.sort()
    if not any(
        second[0] - first[0] >= MIN_WINDOW_SEPARATION_SECONDS
        for i, first in enumerate(eligible)
        for second in eligible[i + 1 :]
    ):
        raise ValueError("score drift is not confirmed in two disjoint, adequately sized windows")
    return eligible


def confirmed_drift_report_pair(
    reports: Iterable[Mapping[str, Any]],
    *,
    model_version: str,
    now: datetime,
) -> list[tuple[datetime, datetime, float]]:
    """Require two durable monitoring reports with enough scores and PSI >= 0.25."""
    current = now.astimezone(timezone.utc)
    eligible = []
    for report in reports:
        if report.get("model_version") != model_version:
            continue
        score = report.get("score_psi")
        window = report.get("window")
        if not isinstance(score, Mapping) or not isinstance(window, Mapping):
            continue
        try:
            start = datetime.fromisoformat(str(window["from"]).replace("Z", "+00:00"))
            timestamp = datetime.fromisoformat(str(window["to"]).replace("Z", "+00:00"))
            value = float(score["psi"])
            count = int(score["n"])
        except (KeyError, TypeError, ValueError):
            continue
        if start.tzinfo is None or timestamp.tzinfo is None or not math.isfinite(value):
            continue
        start = start.astimezone(timezone.utc)
        timestamp = timestamp.astimezone(timezone.utc)
        quality = report.get("input_quality")
        csi = report.get("csi")
        if not isinstance(quality, Mapping) or not isinstance(csi, Mapping):
            continue
        if quality.get("status") != "stable" or not isinstance(quality.get("rows"), int) or quality["rows"] < count:
            continue
        ranked = csi.get("ranked")
        if csi.get("unavailable_features") or not isinstance(ranked, list) or not ranked:
            continue
        try:
            rates = [
                (float(row["missing_rate"]), float(row["expected_missing_rate"]))
                for row in ranked
            ]
        except (KeyError, TypeError, ValueError):
            continue
        if any(not (0 <= actual <= 1 and 0 <= expected <= 1) or actual - expected > 0.05
               for actual, expected in rates):
            continue
        if start >= timestamp:
            continue
        age = (current - timestamp).total_seconds()
        if 0 <= age <= MAX_SIGNAL_AGE_SECONDS and count >= MIN_EVENTS and value >= PSI_THRESHOLD:
            eligible.append((start, timestamp, value))
    eligible.sort(key=lambda window: (window[1], window[0], window[2]), reverse=True)
    for second in eligible:
        for first in eligible:
            if first[1] <= second[0]:
                return [first, second]
    raise ValueError("score drift is not confirmed in two fresh, non-overlapping monitoring windows with healthy input evidence")


def confirmed_drift_reports(
    reports: Iterable[Mapping[str, Any]], *, model_version: str, now: datetime,
) -> list[tuple[datetime, float]]:
    return [(end, psi) for _, end, psi in confirmed_drift_report_pair(
        reports, model_version=model_version, now=now,
    )]


def retraining_evidence_revision(model_version: str, windows: list[dict], snapshot_sha256: str) -> str:
    boundaries = [[window["start"], window["end"]] for window in windows]
    canonical = json.dumps([model_version, boundaries, snapshot_sha256], separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def evidence_revision(reports: Iterable[Mapping[str, Any]], *, model_version: str) -> str:
    """Fingerprint the exact accepted report evidence for a model version.

    Reports are canonicalized and sorted so S3 listing order cannot change the
    revision. The revision changes whenever any report content changes.
    """
    matching = [report for report in reports if report.get("model_version") == model_version]
    if not matching:
        raise ValueError("cannot revise missing monitoring evidence")
    encoded = sorted(
        json.dumps(report, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
        for report in matching
    )
    canonical = json.dumps(encoded, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def validate_snapshot_manifest(manifest: Mapping[str, Any], *, expected_id: str | None = None) -> dict:
    if manifest.get("schema_version") != 1:
        raise ValueError("unsupported snapshot manifest schema")
    snapshot_id = manifest.get("snapshot_id")
    if not isinstance(snapshot_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", snapshot_id):
        raise ValueError("invalid snapshot_id")
    if expected_id is not None and snapshot_id != expected_id:
        raise ValueError("manifest snapshot_id does not match its immutable path")
    created = manifest.get("created_at_utc")
    try:
        stamp = datetime.fromisoformat(str(created).replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError("manifest created_at_utc is invalid") from exc
    if stamp.tzinfo is None:
        raise ValueError("manifest created_at_utc must include a timezone")
    tables = manifest.get("tables")
    if not isinstance(tables, Mapping) or "application_train" not in tables:
        raise ValueError("manifest must publish application_train")
    entry = tables["application_train"]
    if not isinstance(entry, Mapping) or entry.get("format") != "csv":
        raise ValueError("application_train must be a CSV table")
    key = entry.get("key")
    if not isinstance(key, str) or not key or key.startswith("/") or ".." in key.split("/"):
        raise ValueError("application_train key must be a safe relative object key")
    digest = entry.get("sha256")
    if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ValueError("application_train SHA256 is invalid")
    size, rows = entry.get("bytes"), entry.get("row_count")
    if not isinstance(size, int) or size <= 0 or not isinstance(rows, int) or rows < MIN_EVENTS:
        raise ValueError("application_train manifest size/row_count is invalid or too small")
    result = {"snapshot_id": snapshot_id, "created_at_utc": stamp.astimezone(timezone.utc).isoformat(), **dict(entry)}
    if "new_labels" in manifest:
        result["new_labels"] = manifest["new_labels"]
    return result


def validate_feature_contract(contract: Mapping[str, Any], feature_manifest: Mapping[str, Any] | None = None) -> dict:
    """Validate the exact serving contract recorded on a registered model version."""
    version = contract.get("feature_set_version")
    digest = contract.get("feature_set_sha256")
    signature = contract.get("model_signature")
    features = signature.get("inputs") if isinstance(signature, Mapping) else None
    if version not in FEATURE_SETS:
        raise ValueError("registered model has an unsupported feature_set_version")
    expected = list(FEATURE_SETS[version])
    if not isinstance(features, list) or not features or any(not isinstance(x, str) for x in features):
        raise ValueError("registered model feature contract has no ordered model_signature.inputs")
    if features != expected:
        raise ValueError("registered model feature contract is incompatible with the packaged feature catalog")
    if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ValueError("registered model feature_set_sha256 is missing or invalid")
    if feature_manifest is None:
        raise ValueError("registered model version has no immutable feature catalog manifest")
    if feature_manifest.get("version") != version or not isinstance(feature_manifest.get("features"), list):
        raise ValueError("registered model feature catalog manifest is incompatible")
    canonical = {"version": version, "features": feature_manifest["features"]}
    computed = hashlib.sha256(json.dumps(canonical, sort_keys=True).encode()).hexdigest()
    manifest_features = [item.get("name") for item in feature_manifest["features"] if isinstance(item, Mapping)]
    if (computed != digest or digest != FEATURE_SET_SHA256[version] or manifest_features != features
            or len(manifest_features) != len(feature_manifest["features"])):
        raise ValueError("registered model feature catalog digest or order does not match its contract")
    return {"feature_set_version": version, "feature_set_sha256": digest, "features": features}


def validate_retraining_config(config: Mapping[str, Any], contract: Mapping[str, Any]) -> dict:
    """Pin config to the exact model version's feature contract, rejecting overrides."""
    normalized = dict(config)
    for key, expected in (("feature_set_version", contract["feature_set_version"]),
                          ("feature_set_sha256", contract["feature_set_sha256"])):
        if key in normalized and normalized[key] != expected:
            raise ValueError(f"retraining config {key} disagrees with the registered model version")
        normalized[key] = expected
    return normalized


def candidate_run_name(canonical_inputs: Mapping[str, Any], *, max_length: int = 120) -> str:
    """Build a readable KFP name whose complete-input digest always survives truncation."""
    canonical = json.dumps(canonical_inputs, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:24]
    source = canonical_inputs.get("retraining_source", {})
    if not isinstance(source, Mapping):
        source = {}
    readable = f"retrain-{source.get('model_version', 'candidate')}-{source.get('snapshot_id', 'snapshot')}"
    readable = re.sub(r"[^a-zA-Z0-9-]", "-", readable).strip("-")
    if max_length <= len(digest) + 1:
        raise ValueError("max_length is too short to preserve the run-input digest")
    return f"{readable[:max_length - len(digest) - 1].rstrip('-')}-{digest}"


def verify_retraining_snapshot_payload(payload: bytes, retraining_source: Mapping[str, Any]) -> str:
    """Require the fetched training payload to match the pinned snapshot checksum."""
    expected = retraining_source.get("snapshot_sha256")
    if not isinstance(expected, str) or not re.fullmatch(r"[0-9a-f]{64}", expected):
        raise ValueError("retraining_source.snapshot_sha256 is missing or invalid")
    actual = hashlib.sha256(payload).hexdigest()
    if actual != expected:
        raise ValueError("fetched training payload SHA256 does not match retraining_source.snapshot_sha256")
    return actual


def verify_published_manifest(
    pointer: Mapping[str, Any],
    manifest_body: bytes,
    *,
    prefix: str,
    now: datetime | None = None,
) -> tuple[dict, dict]:
    """Verify latest pointer integrity and require its exact immutable manifest path."""
    if pointer.get("schema_version") != 1:
        raise ValueError("unsupported warehouse publication pointer schema")
    snapshot_id = pointer.get("snapshot_id")
    if not isinstance(snapshot_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}", snapshot_id):
        raise ValueError("published pointer has an invalid snapshot_id")
    root = f"{prefix.strip('/')}/" if prefix.strip("/") else ""
    if pointer.get("manifest_key") != f"{root}{snapshot_id}/manifest.json":
        raise ValueError("published pointer manifest key is outside its immutable snapshot path")
    try:
        published_at = datetime.fromisoformat(str(pointer["published_at_utc"]).replace("Z", "+00:00"))
    except (KeyError, ValueError) as exc:
        raise ValueError("published pointer timestamp is invalid") from exc
    if published_at.tzinfo is None:
        raise ValueError("published pointer timestamp must include a timezone")
    current = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    age = (current - published_at.astimezone(timezone.utc)).total_seconds()
    if age < 0 or age > MAX_PUBLISHED_SNAPSHOT_AGE_SECONDS:
        raise ValueError("published labeled snapshot is stale or future-dated")
    digest = pointer.get("manifest_sha256")
    if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ValueError("published pointer manifest SHA256 is invalid")
    if hashlib.sha256(manifest_body).hexdigest() != digest:
        raise ValueError("published manifest failed pointer SHA256 verification")
    try:
        manifest = json.loads(manifest_body)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("published manifest is not valid JSON") from exc
    return validate_snapshot_manifest(manifest, expected_id=snapshot_id), manifest


def verify_labeled_csv(
    body: bytes,
    entry: Mapping[str, Any],
    *,
    required_features: Iterable[str] = FEATURE_SETS["legacy-v1"],
) -> dict:
    """Verify object integrity and application_train's key/label contract."""
    if len(body) != entry["bytes"] or hashlib.sha256(body).hexdigest() != entry["sha256"]:
        raise ValueError("application_train object failed manifest size/SHA256 verification")
    try:
        text = body.decode("utf-8-sig")
        reader = csv.DictReader(io.StringIO(text))
        headers = reader.fieldnames or []
        rows = list(reader)
    except (UnicodeDecodeError, csv.Error) as exc:
        raise ValueError("application_train is not a valid UTF-8 CSV") from exc
    if len(headers) != len(set(headers)) or not {"SK_ID_CURR", "TARGET"}.issubset(headers):
        raise ValueError("application_train requires unique headers including SK_ID_CURR and TARGET")
    required_features = set(required_features)
    missing_features = sorted(required_features - set(headers))
    if missing_features:
        raise ValueError(f"application_train is missing model features: {missing_features}")
    if len(rows) != entry["row_count"] or len(rows) < MIN_EVENTS:
        raise ValueError("application_train row count does not match manifest or minimum")
    seen = set()
    positives = 0
    for row in rows:
        key = row.get("SK_ID_CURR")
        label = row.get("TARGET")
        if not key or key in seen or label not in {"0", "1"}:
            raise ValueError("application_train contains missing/duplicate keys or invalid labels")
        for name in NUMERIC_FEATURES.intersection(required_features):
            value = row.get(name, "")
            if value == "":
                continue
            try:
                numeric = float(value)
            except ValueError as exc:
                raise ValueError(f"application_train contains a non-numeric value for {name}") from exc
            if not math.isfinite(numeric):
                raise ValueError(f"application_train contains a non-finite value for {name}")
        seen.add(key)
        positives += label == "1"
    if positives == 0 or positives == len(rows):
        raise ValueError("application_train target must contain both classes")
    return {"rows": len(rows), "positive_rows": positives}


def choose_disjoint_snapshots(manifests: Iterable[Mapping[str, Any]]) -> tuple[dict, dict]:
    """Choose the newest two distinct labeled snapshots, newest first."""
    validated = [validate_snapshot_manifest(m) for m in manifests]
    unique = {item["snapshot_id"]: item for item in validated}
    ordered = sorted(unique.values(), key=lambda item: item["created_at_utc"], reverse=True)
    if len(ordered) < 2:
        raise ValueError("two distinct labeled snapshots are required")
    return ordered[0], ordered[1]


MIN_NEW_LABELS = 100


# Champions registered before this instant were trained before the training lineage recorded the data checksum
# (dataset.source_file_sha256). Like v1's grandfathering in ADR-0026 they may be judged on the declared labels alone; a
# champion trained later without the checksum is refused.
LINEAGE_CHECKSUM_REQUIRED_FROM = datetime(2026, 12, 4, tzinfo=timezone.utc)
GRANDFATHERED = "champion_lineage_grandfathered"


def retraining_circuit_breaker(snapshot: Mapping[str, Any], champion: Mapping[str, Any]) -> dict:
    """Allow supervised retraining only on NEW outcome labels; otherwise block and say why.

    The same data trains the same model, and labels taken from the champion's own decisions would be a feedback loop, so
    drift alone never retrains. The published snapshot must declare ``new_labels`` (count of outcomes observed after the
    champion's training data, ``outcomes_through_utc``), differ in checksum from the champion's training file and be newer
    than the champion's training run. ``drill_id`` marks a snapshot that is explicitly new labelled data for a drill.
    ``champion`` carries ``source_file_sha256`` and ``trained_at_utc`` from the registered version's lineage, and may
    carry ``recorded_sha256`` (other known training checksums).

    A champion trained before LINEAGE_CHECKSUM_REQUIRED_FROM with no recorded checksum is grandfathered: the snapshot then
    needs at least one declared label, an outcome cutoff after the training time and a checksum unlike any recorded one,
    and the decision notes ``champion_lineage_grandfathered``. A later champion without the checksum is refused.
    """
    reasons: list[str] = []
    notes: list[str] = []
    declared = snapshot.get("new_labels")
    trained = None
    try:
        trained = datetime.fromisoformat(str(champion.get("trained_at_utc")).replace("Z", "+00:00"))
        if trained.tzinfo is None:
            raise ValueError
    except ValueError:
        trained = None
        reasons.append("the champion's training time is unknown, so newness cannot be shown")
    champion_digest = champion.get("source_file_sha256")
    has_digest = isinstance(champion_digest, str) and re.fullmatch(r"[0-9a-f]{64}", champion_digest) is not None
    grandfathered = False
    if not has_digest and trained is not None:
        if trained < LINEAGE_CHECKSUM_REQUIRED_FROM:
            grandfathered = True
            notes.append(GRANDFATHERED)
        else:
            reasons.append("the champion's training data checksum is missing and it was trained after lineage became mandatory")
    elif not has_digest:
        reasons.append("the champion's training data checksum is unknown, so newness cannot be shown")
    elif champion_digest == snapshot.get("sha256"):
        reasons.append("the snapshot is the champion's own training data (same checksum)")
    recorded = {d for d in champion.get("recorded_sha256") or [] if isinstance(d, str)}
    if snapshot.get("sha256") in recorded:
        reasons.append("the snapshot checksum matches a recorded training checksum of the champion")
    count = None
    observed = None
    if not isinstance(declared, Mapping):
        reasons.append("the published snapshot does not declare new outcome labels (new_labels)")
    else:
        count = declared.get("count")
        minimum = 1 if grandfathered else MIN_NEW_LABELS
        if not isinstance(count, int) or isinstance(count, bool) or count < minimum:
            reasons.append(f"fewer than {minimum} new outcome labels declared (count={count!r})")
        try:
            observed = datetime.fromisoformat(str(declared.get("outcomes_through_utc")).replace("Z", "+00:00"))
            if observed.tzinfo is None:
                raise ValueError
        except ValueError:
            observed = None
            reasons.append("new_labels.outcomes_through_utc is missing or has no timezone")
    if trained is not None:
        created = datetime.fromisoformat(str(snapshot["created_at_utc"]).replace("Z", "+00:00"))
        if created <= trained:
            reasons.append("the snapshot is not newer than the champion's training run")
        if observed is not None and observed <= trained:
            reasons.append("no outcome in the snapshot was observed after the champion was trained")
    return {
        "allowed": not reasons,
        "reasons": reasons,
        "notes": notes,
        "snapshot_id": snapshot.get("snapshot_id"),
        "snapshot_sha256": snapshot.get("sha256"),
        "new_label_count": count if isinstance(count, int) and not isinstance(count, bool) else None,
        "drill_id": declared.get("drill_id") if isinstance(declared, Mapping) else None,
    }


def build_policy_review_package(
    model_version: str,
    drift_windows: Iterable[tuple[datetime, float]],
    curve_rows: Iterable[Mapping[str, Any]],
    recommendation_rows: Iterable[Mapping[str, Any]],
    *,
    now: datetime,
) -> dict:
    """What sustained score drift sends instead of a retrained model: the strategy evidence for a human decision.

    Nothing here changes a cutoff. Cutoffs change only through a signed contracts/policy/credit_policy.yaml.
    """
    windows = sorted((end, float(psi)) for end, psi in drift_windows)
    if len(windows) < 2:
        raise ValueError("a policy review package needs two confirmed drift windows")
    curve, recommendation = [dict(r) for r in curve_rows], [dict(r) for r in recommendation_rows]
    if not recommendation:
        raise ValueError("no policy_recommendation rows for this model version; reporting publish has not run")
    body = {
        "schema_version": 1,
        "model_version": model_version,
        "kind": "policy_review",
        "evidence": {
            "drift_windows": [{"window_end_utc": end.astimezone(timezone.utc).isoformat(), "score_psi": psi} for end, psi in windows],
            "policy_strategy_curve": curve,
            "policy_recommendation": recommendation,
        },
        "notify": ["model_owner", "credit_risk_manager"],
        "decision": {
            "status": "awaiting_human_review",
            "policy_change": "none; cutoffs change only through a signed contracts/policy/credit_policy.yaml",
            "retraining": "not triggered by drift; needs new labelled outcomes (retraining circuit breaker)",
        },
    }
    digest = hashlib.sha256(json.dumps(body, sort_keys=True, default=str).encode()).hexdigest()
    return {**body, "generated_at_utc": now.astimezone(timezone.utc).isoformat(), "package_sha256": digest,
            "package_id": f"{model_version}-{windows[-1][0].astimezone(timezone.utc):%Y%m%dT%H%M%SZ}"}
