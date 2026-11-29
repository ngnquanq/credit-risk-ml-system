"""CLI: python -m monitoring.main  (the CronJob entrypoint, see deploy/cronjob.yaml).

Reads decision events (``hc.scoring`` window or a JSONL file), the routed champion's bins from the bundle store and,
optionally, raw inputs from ClickHouse; writes one JSON report, one ``model.monitoring`` log event and Prometheus text.

Metrics delivery: a CronJob has no endpoint to scrape, so the text goes to ``--prom-file`` (a textfile collector or a
sidecar can pick it up) and, when ``--pushgateway-url`` is set, to a Pushgateway. The log event carries the same numbers.
Exit code 0 on success whatever the stability status (a shift is a finding, not a failure); 1 when the job cannot run.
"""

from __future__ import annotations

import argparse
from http.client import HTTPConnection, HTTPSConnection
import json
import os
from pathlib import Path
import sys
from urllib.parse import urlsplit

from loguru import logger

from monitoring import bundles, events as ev, inputs, prometheus, report as rep

LOG_FIELDS = ("score_psi", "shadow", "decisions", "overall_status", "events")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Model stability monitoring over decision events")
    p.add_argument("--events-file", help="JSONL of decision events, '-' for stdin; otherwise read the topic from Kafka")
    p.add_argument("--kafka-topic", default=os.getenv("SCORING_TOPIC"),
                   help="Decision-event topic (env SCORING_TOPIC, from the shared-topics ConfigMap); needs KAFKA_BOOTSTRAP_SERVERS")
    p.add_argument("--window-hours", type=float, default=24.0, help="Kafka window ending now (default 24)")
    p.add_argument("--model-version", help="Version to monitor; default: champion in --routing-file")
    p.add_argument("--routing-file", default=os.getenv("ROUTING_FILE", "/etc/scoring-routing/routing.json"))
    p.add_argument("--bundle-dir", help="Local bundle folders <dir>/<version>/ instead of the bucket (testing)")
    p.add_argument("--bundle-bucket", default=os.getenv("BUNDLE_BUCKET", "model-bundles"))
    p.add_argument("--clickhouse", action="store_true", help="Read raw inputs from ClickHouse for CSI")
    p.add_argument("--min-events", type=int, default=rep.MIN_EVENTS)
    p.add_argument("--report-out", default="/tmp/monitoring/report.json")
    p.add_argument("--prom-file", default="/tmp/monitoring/model_monitoring.prom")
    p.add_argument("--pushgateway-url", default=os.getenv("PUSHGATEWAY_URL"))
    return p


def _clickhouse_reader() -> inputs.ClickHouseInputReader:
    import clickhouse_connect

    client = clickhouse_connect.get_client(
        host=os.environ["CLICKHOUSE_HOST"],
        port=int(os.getenv("CLICKHOUSE_PORT", "8123")),
        username=os.environ["CLICKHOUSE_USER"],
        password=os.environ.get("CLICKHOUSE_PASSWORD", ""),
        settings={"readonly": 1},
    )
    return inputs.ClickHouseInputReader(client, database=os.getenv("CLICKHOUSE_DATABASE", inputs.DEFAULT_DATABASE))


def _push(url: str, text: str) -> None:
    endpoint = urlsplit(url)
    if (
        endpoint.scheme not in {"http", "https"} or not endpoint.hostname
        or endpoint.username is not None or endpoint.query or endpoint.fragment
    ):
        raise ValueError("Pushgateway URL must be an HTTP(S) base URL without credentials, query or fragment")
    connection_type = HTTPSConnection if endpoint.scheme == "https" else HTTPConnection
    connection = connection_type(endpoint.hostname, port=endpoint.port, timeout=10)
    path = f"{endpoint.path.rstrip('/')}/metrics/job/model_monitoring"
    try:
        connection.request("PUT", path, body=text.encode("utf-8"), headers={"Content-Type": "text/plain; version=0.0.4"})
        with connection.getresponse() as response:
            if not 200 <= response.status < 300:
                raise OSError(f"Pushgateway returned HTTP {response.status}")
    finally:
        connection.close()


def run(args: argparse.Namespace, store=None, reader=None, raw_events=None) -> dict:
    """The job. ``store``, ``reader`` and ``raw_events`` can be injected (tests); otherwise built from ``args``."""
    window = None
    if raw_events is None:
        if args.events_file:
            raw_events = ev.JsonlEventSource(sys.stdin if args.events_file == "-" else open(args.events_file, encoding="utf-8")).read()
        else:
            if not args.kafka_topic:
                raise ValueError("Give --events-file or --kafka-topic (or set SCORING_TOPIC)")
            window = ev.window(args.window_hours)
            raw_events = ev.KafkaEventSource(os.environ["KAFKA_BOOTSTRAP_SERVERS"], args.kafka_topic, *window).read()
    parsed, duplicates = ev.dedupe(ev.parse_event(r) for r in raw_events)

    version = args.model_version
    if not version:
        version = str(json.loads(Path(args.routing_file).read_text(encoding="utf-8"))["champion"])
    if store is None:
        store = bundles.DirBundleStore(args.bundle_dir) if args.bundle_dir else bundles.S3BundleStore(os.environ["SERVING_MINIO_URL"], args.bundle_bucket)
    score_spec = store.get_json(version, "score_bins.json")
    try:
        feature_spec = store.get_json(version, "feature_bins.json")
    except Exception as exc:  # an older bundle without feature_bins still gets the score and decision sections
        logger.warning("No feature_bins for version", event="model.monitoring_no_feature_bins", model_version=version, error=repr(exc)[:200])
        feature_spec = None
    if reader is None and args.clickhouse:
        reader = _clickhouse_reader()

    report = rep.build_report(
        parsed, model_version=version, score_spec=score_spec, feature_spec=feature_spec, reader=reader,
        window=window, duplicates_dropped=duplicates, min_events=args.min_events,
    )
    text = prometheus.render(report)
    for target, content in ((args.report_out, json.dumps(report, indent=2, sort_keys=True) + "\n"), (args.prom_file, text)):
        Path(target).parent.mkdir(parents=True, exist_ok=True)
        Path(target).write_text(content, encoding="utf-8")
    if args.pushgateway_url:
        try:
            _push(args.pushgateway_url, text)
        except OSError as exc:
            logger.warning("Pushgateway unreachable", event="model.monitoring_push_failed", error=repr(exc)[:200])
    top = report["csi"].get("ranked", [])[:5]
    logger.info(
        "Model monitoring report",
        event="model.monitoring",
        model_version=version,
        **{k: report[k] for k in LOG_FIELDS},
        csi_status=report["csi"]["status"],
        csi_top=[{"feature": r["feature"], "csi": r["csi"], "status": r["status"]} for r in top],
    )
    return report


def main(argv=None) -> int:
    from observability import configure_logging

    configure_logging(service="model-monitoring", component="monitoring")
    try:
        run(build_parser().parse_args(argv))
    except Exception as exc:
        logger.error("Monitoring job failed", event="model.monitoring_failed", error=repr(exc)[:300])
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
