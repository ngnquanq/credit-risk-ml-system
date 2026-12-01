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


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--parts", default=",".join(PARTS), help=f"comma separated subset of {','.join(PARTS)}")
    p.add_argument("--thresholds-file", default=os.getenv("THRESHOLDS_FILE", str(Path(__file__).with_name("thresholds.yaml"))))
    p.add_argument("--model-name", default=os.getenv("MLFLOW_MODEL_NAME", "credit_risk_model"))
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


def _download(client: Any, run_id: str, artifact: str, dest: Path) -> Path | None:
    dest.mkdir(parents=True, exist_ok=True)
    try:
        return Path(client.download_artifacts(run_id, artifact, str(dest)))
    except Exception as exc:
        logger.info("artifact not available", artifact=artifact, run_id=run_id, error=repr(exc)[:120])
        return None


class Context:
    """Per-run state: the registry client, the aliased versions and one downloaded bundle per version."""

    def __init__(self, client: Any, model_name: str, work: Path, bundle_factory: Callable[[Path], holdout.Bundle] = holdout.Bundle):
        self.client, self.model_name, self.work, self._factory = client, model_name, work, bundle_factory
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
        if path is None:  # the training run did not stage its holdout: fall back to the development sample, labelled as such
            population, path = "development", _download(ctx.client, mv.run_id, DEVELOPMENT_ARTIFACT, ctx.work / "frames")
        if path is None:
            raise RuntimeError("no labelled frame (staging/holdout.parquet or staging/training.parquet) on the champion run")
        return holdout.score_population(bundle, path, str(mv.version), population)
    raise ValueError(f"unknown part {part!r}")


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
                    ctx = Context(client or _client(), args.model_name, Path(tmp))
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

    configure_logging(service="reporting-publish", component="publish")
    try:
        result = run(build_parser().parse_args(argv))
    except Exception as exc:
        logger.error("reporting publish cannot run", event="reporting_publish_failed", error=repr(exc)[:300])
        return 1
    return 1 if result["failed"] else 0


if __name__ == "__main__":
    sys.exit(main())
