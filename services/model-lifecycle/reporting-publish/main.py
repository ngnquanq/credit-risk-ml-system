"""CLI: ``python -m reporting_publish.main`` (the CronJob entrypoint, see deploy/cronjob.yaml).

Publishes to ClickHouse ``model_monitoring`` (idempotent, ReplacingMergeTree):
  thresholds   from thresholds.yaml
  versions     champion and challenger from the MLflow registry (metrics, feature set, validation, parity gap)
  sign_offs    MLflow version tags ``signoff.<stage>``; a missing tag is published as ``open``
  edges        development score deciles of each version's bundle (score_bins.json), read by mart_final_score_daily
  gains        development gains and AUC / Gini / KS of the champion scored on labelled data, with the serving
               preprocessing and the saved booster (nothing is re-fitted)
Exit 0 when every requested part succeeded, 1 otherwise (parts that can run still run).
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import sys
import tempfile
from typing import Any, Callable, Sequence

from loguru import logger

from reporting_publish import holdout, registry, thresholds as thresholds_mod

PARTS = ("thresholds", "versions", "sign_offs", "edges", "gains")
HOLDOUT_ARTIFACT, DEVELOPMENT_ARTIFACT = "staging/holdout.parquet", "staging/training.parquet"
LINEAGE_ARTIFACT = "lineage.json"
# A missing artifact must fail in seconds, not after the client libraries' default retry ladder (about four minutes).
FAST_FAIL_ENV = {"MLFLOW_HTTP_REQUEST_MAX_RETRIES": "1", "MLFLOW_HTTP_REQUEST_TIMEOUT": "20",
                 "MLFLOW_HTTP_REQUEST_BACKOFF_FACTOR": "1", "AWS_MAX_ATTEMPTS": "2", "AWS_RETRY_MODE": "standard",
                 "MLFLOW_ARTIFACT_DOWNLOAD_TIMEOUT": "60"}


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--parts", default=",".join(PARTS), help=f"comma separated subset of {','.join(PARTS)}")
    p.add_argument("--thresholds-file", default=os.getenv("THRESHOLDS_FILE", str(Path(__file__).with_name("thresholds.yaml"))))
    p.add_argument("--model-name", default=os.getenv("MLFLOW_MODEL_NAME", "credit_risk_model"))
    p.add_argument("--training-data", default=os.getenv("REPORTING_TRAINING_DATA", ""),
                   help="the CSV the champion was trained from (complete_feature_dataset.csv); used to rebuild the holdout "
                        "when the run did not stage one")
    p.add_argument("--dry-run", action="store_true", help="build the rows and print counts, write nothing")
    return p


def _writer():
    from monitoring.clickhouse_writer import ClickHouseWriter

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


class Context:
    """Per-run state: the registry client, the aliased versions and one downloaded bundle per version."""

    def __init__(self, client: Any, model_name: str, work: Path, bundle_factory: Callable[[Path], holdout.Bundle] = holdout.Bundle,
                 training_data: str = ""):
        self.client, self.model_name, self.work, self._factory = client, model_name, work, bundle_factory
        self.training_data = training_data
        self.versions = registry.aliased_versions(client, model_name)
        self._bundles: dict[str, holdout.Bundle | None] = {}

    def bundle(self, mv: Any) -> holdout.Bundle | None:
        key = str(mv.version)
        if key not in self._bundles:
            local = _download(self.client, mv.run_id, "serving", self.work / f"v{key}")
            self._bundles[key] = self._factory(local) if local else None
        return self._bundles[key]


def build_rows(part: str, ctx: Context, thresholds_file: str) -> dict[str, list[dict]]:
    if part == "thresholds":
        return {"reporting_thresholds": thresholds_mod.load(thresholds_file)}
    if part == "sign_offs":
        return {"sign_offs": [r for mv, _ in ctx.versions for r in registry.sign_off_rows(str(mv.version), dict(mv.tags or {}))]}
    if part == "versions":
        rows = []
        for mv, alias in ctx.versions:
            run = ctx.client.get_run(mv.run_id)
            bundle = ctx.bundle(mv)
            gap = bundle.parity_gap() if bundle else None
            rows.append(registry.version_row(mv, alias, run, gap, _feature_set_name(ctx, mv)))
        return {"model_versions": rows}
    if part == "edges":
        rows = []
        for mv, _ in ctx.versions:
            bundle = ctx.bundle(mv)
            if bundle:
                rows += holdout.bin_edge_rows(bundle.score_bins, str(mv.version))
        return {"model_score_bin_edges": rows}
    if part == "gains":
        champion = next(((mv, a) for mv, a in ctx.versions if a == "champion"), None)
        if champion is None:
            raise RuntimeError("no champion alias: nothing to score")
        mv = champion[0]
        bundle = ctx.bundle(mv)
        if bundle is None:
            raise RuntimeError("the champion has no serving bundle in MLflow")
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


def _run_params(ctx: Context, mv: Any) -> dict:
    return dict(getattr(getattr(ctx.client.get_run(mv.run_id), "data", None), "params", None) or {})


def _lineage(ctx: Context, mv: Any) -> dict:
    import json

    path = _download(ctx.client, mv.run_id, LINEAGE_ARTIFACT, ctx.work / f"lineage{mv.version}")
    try:
        return json.loads(path.read_text(encoding="utf-8")) if path else {}
    except ValueError:
        return {}


def _feature_set_name(ctx: Context, mv: Any) -> str | None:
    path = _download(ctx.client, mv.run_id, "model/feature_set.json", ctx.work / f"fs{mv.version}")
    if path is None:
        return None
    import json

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
                if part != "thresholds" and ctx is None:
                    ctx = Context(client or _client(), args.model_name, Path(tmp), training_data=args.training_data)
                tables = build_rows(part, ctx, args.thresholds_file) if ctx else build_rows(part, None, args.thresholds_file)  # type: ignore[arg-type]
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
