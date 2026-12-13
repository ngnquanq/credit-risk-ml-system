"""CLI: ``python -m reporting_publish.main`` (the CronJob entrypoint, see deploy/cronjob.yaml).

Publishes to ClickHouse ``model_monitoring`` (idempotent, ReplacingMergeTree):
  thresholds   from thresholds.yaml
  versions     model version history and current routed and requested model assignments
  sign_offs    MLflow version tags ``signoff.<stage>``; a missing tag is published as ``open``
               Current aliases are published after their sign-off rows.
  edges        development score deciles of each version's bundle (score_bins.json), read by mart_final_score_daily
  policy       the cutoff policy file (contracts/policy/credit_policy.yaml, baked into the image) as policy_versions
  strategy     strategy curve over candidate cutoffs and the policy recommendation anchors on the champion's holdout
               (Siddiqi ch. 12); it only describes, it never changes the policy
  gains        development gains and AUC / Gini / KS of the champion scored on labelled data, with the serving
               preprocessing and the saved booster (nothing is re-fitted)
Exit 0 when every requested part succeeded, 1 otherwise (parts that can run still run).
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sys
import tempfile
from typing import Any, Callable, Sequence

from loguru import logger

from reporting_publish import holdout, registry, strategy, thresholds as thresholds_mod
from validation.gate import TUNING_EXPOSED, validation_evidence

PARTS = ("thresholds", "sign_offs", "versions", "edges", "gains", "policy", "strategy")
HOLDOUT_ARTIFACT, DEVELOPMENT_ARTIFACT = "staging/holdout.parquet", "staging/training.parquet"
LINEAGE_ARTIFACT = "lineage.json"
# A missing artifact must fail in seconds, not after the client libraries' default retry ladder (about four minutes).
FAST_FAIL_ENV = {"MLFLOW_HTTP_REQUEST_MAX_RETRIES": "1", "MLFLOW_HTTP_REQUEST_TIMEOUT": "20",
                 "MLFLOW_HTTP_REQUEST_BACKOFF_FACTOR": "1", "AWS_MAX_ATTEMPTS": "2", "AWS_RETRY_MODE": "standard",
                 "MLFLOW_ARTIFACT_DOWNLOAD_TIMEOUT": "60"}


def _env_float(name: str) -> float | None:
    try:
        return float(os.environ[name])
    except (KeyError, ValueError):
        return None


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--parts", default=",".join(PARTS), help=f"comma separated subset of {','.join(PARTS)}")
    p.add_argument("--thresholds-file", default=os.getenv("THRESHOLDS_FILE", str(Path(__file__).with_name("thresholds.yaml"))))
    p.add_argument("--model-name", default=os.getenv("MLFLOW_MODEL_NAME", "credit_risk_model"))
    p.add_argument("--routing-file", default=os.getenv("ROUTING_FILE", "/etc/scoring-routing/routing.json"))
    p.add_argument("--environment", default=os.getenv("REPORTING_ENVIRONMENT", "dev"))
    p.add_argument("--training-data", default=os.getenv("REPORTING_TRAINING_DATA", ""),
                   help="the CSV the champion was trained from (complete_feature_dataset.csv); used to rebuild the holdout "
                        "when the run did not stage one")
    p.add_argument("--policy-file", default=os.getenv("POLICY_FILE", "/app/policy/credit_policy.yaml"),
                   help="the signed cutoff policy (read only)")
    p.add_argument("--underwriter-capacity-per-day", type=float, default=_env_float("UNDERWRITER_CAPACITY_PER_DAY"),
                   help="applications the underwriters can review per day; with the expected volume it sizes the review band")
    p.add_argument("--expected-daily-volume", type=float, default=_env_float("EXPECTED_DAILY_VOLUME"),
                   help="expected applications per day")
    p.add_argument("--dry-run", action="store_true", help="build the rows and print counts, write nothing")
    return p


def _writer():
    from serving_bundle.reporting import ClickHouseWriter

    return ClickHouseWriter(
        f"http://{os.environ['CLICKHOUSE_HOST']}:{os.getenv('CLICKHOUSE_PORT', '8123')}",
        os.environ["CLICKHOUSE_WRITER_USER"], os.environ["CLICKHOUSE_WRITER_PASSWORD"],
    )


def _client():
    from mlflow import MlflowClient

    return MlflowClient(tracking_uri=os.environ.get("MLFLOW_TRACKING_URI"))


def _listed(client: Any, run_id: str, artifact: str) -> bool | None:
    """True or False from one cheap listing of the artifact's folder; None when the client cannot tell."""
    parent = artifact.rpartition("/")[0]
    try:
        entries = client.list_artifacts(run_id, parent or None)
    except Exception:
        return None
    return any(str(e.path).rstrip("/") == artifact for e in entries)


def _download(client: Any, run_id: str, artifact: str, dest: Path) -> Path | None:
    if _listed(client, run_id, artifact) is False:
        logger.info("artifact not available", artifact=artifact, run_id=run_id, error="not listed on the run")
        return None
    dest.mkdir(parents=True, exist_ok=True)
    try:
        return Path(client.download_artifacts(run_id, artifact, str(dest)))
    except Exception as exc:
        logger.info("artifact not available", artifact=artifact, run_id=run_id, error=repr(exc)[:120])
        return None


def read_routing(path: str) -> dict:
    try:
        routing = json.loads(Path(path).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}  # The first installation may not have routed any model yet.
    if not isinstance(routing, dict) or (routing and "champion" not in routing):
        raise ValueError("invalid scoring routing document")
    return routing if routing.get("champion") else {}  # {"champion": null} is the unrouted document


class Context:
    """Per-run state: the registry client, the route, the requested versions and one downloaded bundle per version."""

    def __init__(self, client: Any, model_name: str, work: Path, bundle_factory: Callable[[Path], holdout.Bundle] = holdout.Bundle,
                 training_data: str = "", *, routing: dict | None = None, environment: str = "dev"):
        self.client, self.model_name, self.work, self._factory = client, model_name, work, bundle_factory
        self.training_data = training_data
        self.routing = routing or {}
        self.environment = environment
        self.observed_at = datetime.now(timezone.utc)
        self.requested = registry.requested_versions(client, model_name)
        versions = {}
        for alias, mv in self.requested.items():
            versions.setdefault(str(mv.version), (mv, alias))
        for role in ("champion", "challenger", "previous"):
            if self.routing.get(role) is not None:
                version = str(self.routing[role])
                if version not in versions:
                    versions[version] = (client.get_model_version(model_name, version), "")
        self.versions = list(versions.values())
        self.champion = versions[str(self.routing["champion"])][0] if self.routing else None
        self._bundles: dict[str, holdout.Bundle | None] = {}

    def bundle(self, mv: Any) -> holdout.Bundle | None:
        key = str(mv.version)
        if key not in self._bundles:
            local = _download(self.client, mv.run_id, "serving", self.work / f"v{key}")
            try:
                self._bundles[key] = self._factory(local) if local else None
            except FileNotFoundError:
                # Evaluation-only registrations can have a serving/ directory holding only Feast metadata.
                self._bundles[key] = None
        return self._bundles[key]


def build_rows(part: str, ctx: Context, thresholds_file: str, args: argparse.Namespace | None = None) -> dict[str, list[dict]]:
    if part == "thresholds":
        return {"reporting_thresholds": thresholds_mod.load(thresholds_file)}
    if part == "policy":
        return {"policy_versions": strategy.policy_version_rows(strategy.read_policy(_arg(args, "policy_file")))}
    if part == "strategy":
        return _strategy_rows(ctx, args)
    if part == "sign_offs":
        return {
            "sign_offs": [r for mv, _ in ctx.versions for r in registry.sign_off_rows(str(mv.version), dict(mv.tags or {}))],
        }
    if part == "versions":
        rows = []
        for mv, alias in ctx.versions:
            run = ctx.client.get_run(mv.run_id)
            try:
                bundle = ctx.bundle(mv)
                gap = bundle.parity_gap() if bundle else None
            except (ValueError, OSError, KeyError) as exc:
                logger.warning("Parity evidence unavailable", model_version=str(mv.version), error=type(exc).__name__)
                gap = None
            rows.append(registry.version_row(mv, alias, run, gap, _feature_set_name(ctx, mv)))
        return {
            "model_role_assignments": registry.assignment_rows(ctx.environment, ctx.routing, ctx.requested, ctx.observed_at),
            "model_versions": rows,
        }
    if part == "edges":
        rows = []
        for mv, _ in ctx.versions:
            bundle = ctx.bundle(mv)
            if bundle:
                rows += holdout.bin_edge_rows(bundle.score_bins, str(mv.version))
        return {"model_score_bin_edges": rows}
    if part == "gains":
        mv, bundle = _champion(ctx)
        population, path = "holdout", _download(ctx.client, mv.run_id, HOLDOUT_ARTIFACT, ctx.work / "frames")
        if path is None and ctx.training_data:
            # The run did not stage its holdout: rebuild it as train_register.py splits it and prove it against the bundle.
            if not Path(ctx.training_data).is_file():
                raise RuntimeError(f"the training data {ctx.training_data!r} is not readable; cannot rebuild the holdout")
            return holdout.score_rebuilt(bundle, ctx.training_data, str(mv.version), _run_params(ctx, mv), _lineage(ctx, mv))
        if path is None:  # nothing to rebuild from: fall back to the development sample, labelled as such
            population, path = "development", _download(ctx.client, mv.run_id, DEVELOPMENT_ARTIFACT, ctx.work / "frames")
        if path is None:
            raise RuntimeError("no labelled frame (staging/holdout.parquet or staging/training.parquet) on the champion run")
        return holdout.score_population(bundle, path, str(mv.version), population)
    raise ValueError(f"unknown part {part!r}")


def _arg(args: argparse.Namespace | None, name: str) -> Any:
    if args is None:
        raise RuntimeError(f"{name} needs the parsed arguments")
    return getattr(args, name)


def _champion(ctx: Context) -> tuple[Any, holdout.Bundle]:
    champion = ctx.champion
    if champion is None:
        raise RuntimeError("no routed champion: nothing to score")
    data = ctx.client.get_run(champion.run_id).data
    tags = {**(getattr(data, "tags", None) or {}), **(champion.tags or {})}
    if validation_evidence(tags, data.metrics) == TUNING_EXPOSED:
        raise RuntimeError("routed champion has tuning-exposed validation evidence")
    bundle = ctx.bundle(champion)
    if bundle is None:
        raise RuntimeError("the champion has no serving bundle in MLflow")
    return champion, bundle


def _strategy_rows(ctx: Context, args: argparse.Namespace | None) -> dict[str, list[dict]]:
    """Curve and anchors on the champion's holdout (staged, else rebuilt and verified). Never the development sample:
    a cutoff chosen on training rows would flatter the model."""
    mv, bundle = _champion(ctx)
    policy = strategy.read_policy(_arg(args, "policy_file"))
    path = _download(ctx.client, mv.run_id, HOLDOUT_ARTIFACT, ctx.work / "frames")
    if path is not None:
        features, y = holdout.labelled_frame(path)
        proba = bundle.predict(features)
    elif ctx.training_data and Path(ctx.training_data).is_file():
        y, proba, _ = holdout.rebuilt_scores(bundle, ctx.training_data, _run_params(ctx, mv), _lineage(ctx, mv))
    else:
        raise RuntimeError("no holdout: the run staged none and the training data is not readable to rebuild it")
    version = str(mv.version)
    kwargs = dict(approve_below=policy["approve_below"], reject_above=policy["reject_above"])
    return {
        "policy_strategy_curve": strategy.curve_rows(y, proba, version, **kwargs),
        "policy_recommendation": strategy.recommendation_rows(
            y, proba, version, underwriter_capacity_per_day=_arg(args, "underwriter_capacity_per_day"),
            expected_daily_volume=_arg(args, "expected_daily_volume"), **kwargs,
            policy_version=str(policy["policy_version"]), policy_signed=strategy.policy_version_rows(policy)[0]["is_signed"] == 1),
    }


def _run_params(ctx: Context, mv: Any) -> dict:
    return dict(getattr(getattr(ctx.client.get_run(mv.run_id), "data", None), "params", None) or {})


def _lineage(ctx: Context, mv: Any) -> dict:
    path = _download(ctx.client, mv.run_id, LINEAGE_ARTIFACT, ctx.work / f"lineage{mv.version}")
    try:
        return json.loads(path.read_text(encoding="utf-8")) if path else {}
    except ValueError:
        return {}


def _feature_set_name(ctx: Context, mv: Any) -> str | None:
    path = _download(ctx.client, mv.run_id, "model/feature_set.json", ctx.work / f"fs{mv.version}")
    if path is None:
        return None
    try:
        return str(json.loads(path.read_text(encoding="utf-8")).get("version") or "") or None
    except ValueError:
        return None


def run(args: argparse.Namespace, writer: Any = None, client: Any = None) -> dict[str, Any]:
    parts = [p.strip() for p in args.parts.split(",") if p.strip()]
    unknown = set(parts) - set(PARTS)
    if unknown:
        raise ValueError(f"unknown parts: {sorted(unknown)}")
    result: dict[str, Any] = {"written": {}, "failed": {}}
    with tempfile.TemporaryDirectory(prefix="reporting-publish-") as tmp:
        ctx = None
        for part in parts:
            try:
                if part not in ("thresholds", "policy") and ctx is None:
                    ctx = Context(client or _client(), args.model_name, Path(tmp), training_data=args.training_data,
                                  routing=read_routing(args.routing_file), environment=args.environment)
                tables = build_rows(part, ctx, args.thresholds_file, args)  # type: ignore[arg-type]
                if args.dry_run:
                    result["written"][part] = {t: len(r) for t, r in tables.items()}
                    continue
                sink = writer or _writer()
                result["written"][part] = {t: sink.insert(t, r) for t, r in tables.items()}
            except Exception as exc:
                result["failed"][part] = repr(exc)[:300]
                logger.error("reporting publish part failed", event="reporting_publish_failed", part=part, error=repr(exc)[:300])
    logger.info("reporting publish finished", event="reporting_publish", **result)
    return result


def main(argv: Sequence[str] | None = None) -> int:
    from observability import configure_logging

    for key, value in FAST_FAIL_ENV.items():
        os.environ.setdefault(key, value)
    configure_logging(service="reporting-publish", component="publish")
    try:
        result = run(build_parser().parse_args(argv))
    except Exception as exc:
        logger.error("reporting publish cannot run", event="reporting_publish_failed", error=repr(exc)[:300])
        return 1
    return 1 if result["failed"] else 0


if __name__ == "__main__":
    sys.exit(main())
