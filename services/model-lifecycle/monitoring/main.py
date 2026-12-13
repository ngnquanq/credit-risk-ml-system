"""CLI: python -m monitoring.main  (the CronJob entrypoint, see deploy/cronjob.yaml).

Reads decision events (``hc.scoring`` window or a JSONL file), the routed champion's bins from the bundle store and,
optionally, raw inputs from ClickHouse; writes one JSON report, one ``model.monitoring`` log event and Prometheus text.

Metrics delivery: a CronJob has no endpoint to scrape, so the text goes to ``--prom-file`` (a textfile collector or a
sidecar can pick it up) and, when ``--pushgateway-url`` is set, to a Pushgateway. The log event carries the same numbers.
Exit code 0 on success whatever the stability status (a shift is a finding, not a failure); 1 when the job cannot run.
"""

from __future__ import annotations

import argparse
from contextlib import ExitStack, closing
from http.client import HTTPConnection, HTTPSConnection
import json
import os
from pathlib import Path
import sys
from datetime import datetime, timezone
import hashlib
from urllib.parse import urlsplit

from loguru import logger

from monitoring import bundles, events as ev, inputs, prometheus, publish, report as rep

LOG_FIELDS = ("score_psi", "shadow", "decisions", "overall_status", "events")


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="Model stability monitoring over decision events")
    p.add_argument("--events-file", help="JSONL of decision events, '-' for stdin; otherwise read the topic from Kafka")
    p.add_argument("--kafka-topic", default=os.getenv("SCORING_TOPIC"),
                   help="Decision-event topic (env SCORING_TOPIC, from the shared-topics ConfigMap); needs KAFKA_BOOTSTRAP_SERVERS")
    p.add_argument("--window-hours", type=float, default=24.0, help="Kafka window ending now (default 24)")
    p.add_argument("--window-start", help="ISO-8601 start (with timezone) of an explicit event window")
    p.add_argument("--window-end", help="ISO-8601 end (with timezone) of an explicit event window")
    p.add_argument("--model-version", help="Version to monitor; default: champion in --routing-file")
    p.add_argument("--manifest-sha256",
                   help="Pinned manifest hash for --model-version when routing.json no longer lists it (replaying a past version)")
    p.add_argument("--routing-file", default=os.getenv("ROUTING_FILE", "/etc/scoring-routing/routing.json"))
    p.add_argument("--bundle-dir", help="Local bundle folders <dir>/<version>/ instead of the bucket (testing)")
    p.add_argument("--bundle-bucket", default=os.getenv("BUNDLE_BUCKET", "model-bundles"))
    p.add_argument("--clickhouse", action="store_true", help="Read raw inputs from ClickHouse for CSI")
    p.add_argument("--min-events", type=int, default=rep.MIN_EVENTS)
    p.add_argument("--report-out", default="/tmp/monitoring/report.json")
    p.add_argument("--prom-file", default="/tmp/monitoring/model_monitoring.prom")
    p.add_argument("--pushgateway-url", default=os.getenv("PUSHGATEWAY_URL"))
    p.add_argument("--report-s3-bucket", default=os.getenv("MODEL_MONITORING_REPORT_BUCKET"),
                   help="Optional durable bucket for immutable per-window JSON reports")
    p.add_argument("--report-s3-prefix", default=os.getenv("MODEL_MONITORING_REPORT_PREFIX", "model-monitoring/reports"))
    p.add_argument("--publish-clickhouse", action="store_true",
                   help="Also write the daily rows to ClickHouse model_monitoring (env CLICKHOUSE_WRITER_USER / CLICKHOUSE_WRITER_PASSWORD)")
    return p


def _clickhouse_writer():
    from monitoring.clickhouse_writer import ClickHouseWriter

    host = os.environ["CLICKHOUSE_HOST"]
    return ClickHouseWriter(
        f"http://{host}:{os.getenv('CLICKHOUSE_PORT', '8123')}",
        os.environ["CLICKHOUSE_WRITER_USER"], os.environ["CLICKHOUSE_WRITER_PASSWORD"],
    )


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


def _report_object(prefix, window, version):
    """Use the existing version-hashed key so retries can also read earlier reports."""
    start, end = window[0].astimezone(timezone.utc), window[1].astimezone(timezone.utc)
    version_hash = hashlib.sha256(version.encode("utf-8")).hexdigest()[:24]
    # Both bounds name the report: two runs that share an end but not a start are different windows.
    key = f"{prefix.strip('/')}/{version_hash}/{start:%Y%m%dT%H%M%SZ}-{end:%Y%m%dT%H%M%SZ}.json".lstrip("/")
    import boto3

    session = boto3.session.Session(
        aws_access_key_id=os.getenv("MODEL_MONITORING_REPORT_ACCESS_KEY_ID") or None,
        aws_secret_access_key=os.getenv("MODEL_MONITORING_REPORT_SECRET_ACCESS_KEY") or None,
        region_name=os.getenv("AWS_DEFAULT_REGION", "us-east-1"),
    )
    client = session.client("s3", endpoint_url=os.getenv("MODEL_MONITORING_REPORT_S3_ENDPOINT") or os.getenv("SERVING_MINIO_URL"))
    return client, key


def _read_report(client, bucket, key, window, version, *, lookup=False):
    from botocore.exceptions import ClientError

    try:
        body = client.get_object(Bucket=bucket, Key=key)["Body"]
    except ClientError as exc:
        # S3 can report a missing key as AccessDenied when the caller cannot list the bucket.
        if lookup and exc.response["Error"]["Code"] in {"NoSuchKey", "404", "AccessDenied", "403"}:
            return None
        raise
    with closing(body):
        report = json.load(body)
    bounds = tuple(datetime.fromisoformat(report["window"][key]) for key in ("from", "to"))
    if bounds != window or report["model_version"] != version:
        raise ValueError("durable monitoring report belongs to a different window or model version")
    return report


def _persist_report(client, bucket, key, report, window, version):
    from botocore.exceptions import ClientError

    try:
        client.put_object(
            Bucket=bucket,
            Key=key,
            Body=(json.dumps(report, indent=2, sort_keys=True) + "\n").encode("utf-8"),
            ContentType="application/json",
            IfNoneMatch="*",
        )
    except ClientError as exc:
        if exc.response["Error"]["Code"] not in {"PreconditionFailed", "412"}:
            raise
        return _read_report(client, bucket, key, window, version)
    return report


def _explicit_window(args: argparse.Namespace):
    start, end = getattr(args, "window_start", None), getattr(args, "window_end", None)
    if not start and not end:
        return None
    if not (start and end):
        raise ValueError("Give both --window-start and --window-end")
    bounds = tuple(datetime.fromisoformat(value.replace("Z", "+00:00")) for value in (start, end))
    if any(b.tzinfo is None for b in bounds) or bounds[0] >= bounds[1]:
        raise ValueError("The window needs timezone-aware bounds with start before end")
    return bounds


def run(args: argparse.Namespace, store=None, reader=None, raw_events=None, writer=None) -> dict:
    """The job. ``store``, ``reader`` and ``raw_events`` can be injected (tests); otherwise built from ``args``."""
    window = _explicit_window(args)
    if raw_events is None and not args.events_file:
        if not args.kafka_topic:
            raise ValueError("Give --events-file or --kafka-topic (or set SCORING_TOPIC)")
        window = window or ev.window(args.window_hours)
    if args.report_s3_bucket and window is None:
        raise ValueError("A durable report needs a bounded window: use --kafka-topic or give --window-start and --window-end")
    routing = json.loads(Path(args.routing_file).read_text(encoding="utf-8"))
    version = args.model_version or str(routing["champion"])
    roles = routing.get("roles", {})
    bundle_uri = next(
        (roles.get(role, {}).get("bundle_uri") for role in ("champion", "challenger", "previous")
         if str(routing.get(role)) == version),
        None,
    )
    pinned = getattr(args, "manifest_sha256", None)
    routed = routing.get("manifests", {}).get(version)
    if pinned and routed and pinned != routed:
        raise ValueError(f"--manifest-sha256 differs from the digest routing pins for version {version}")
    publish_clickhouse = writer is not None or getattr(args, "publish_clickhouse", False)
    report = durable_report = None
    bucket = args.report_s3_bucket
    if bucket:
        client, key = _report_object(args.report_s3_prefix, window, version)
        durable_report = f"s3://{bucket}/{key}"
        report = _read_report(client, bucket, key, window, version, lookup=True)
    if report is None or publish_clickhouse:
        if store is None:
            store = bundles.DirBundleStore(args.bundle_dir) if args.bundle_dir else bundles.S3BundleStore(os.environ["SERVING_MINIO_URL"], args.bundle_bucket)
        if bundle_uri and not args.bundle_dir:
            score_spec, feature_spec = bundles.load_bins(store, version, routed or pinned, bundle_uri=bundle_uri)
        else:
            score_spec, feature_spec = bundles.load_bins(store, version, routed or pinned)
    if report is None:
        source = None
        with ExitStack() as stack:
            if raw_events is None:
                if args.events_file:
                    stream = sys.stdin if args.events_file == "-" else stack.enter_context(open(args.events_file, encoding="utf-8"))
                    source = ev.JsonlEventSource(stream)
                else:
                    source = ev.KafkaEventSource(os.environ["KAFKA_BOOTSTRAP_SERVERS"], args.kafka_topic, *window)
                raw_events = source.read()
            parsed, duplicates = ev.dedupe(ev.parse_event(r) for r in raw_events)

        if reader is None and args.clickhouse:
            reader = _clickhouse_reader()
        override_reader = None
        if os.getenv("MONITORING_DATABASE_URL"):
            import psycopg

            connection = psycopg.connect(
                os.environ["MONITORING_DATABASE_URL"],
                options="-c default_transaction_read_only=on",
            )
            override_reader = inputs.PostgresOverrideReader(connection)
        override_window = window or ev.window(args.window_hours)
        try:
            override_rows = override_reader.read(*override_window) if override_reader is not None else None
            report = rep.build_report(
                parsed, model_version=version, score_spec=score_spec, feature_spec=feature_spec, reader=reader,
                window=window, duplicates_dropped=duplicates, min_events=args.min_events,
                override_rows=override_rows,
            )
        finally:
            if override_reader is not None:
                override_reader.close()
        if isinstance(source, ev.JsonlEventSource):
            report["source"] = {"type": "jsonl", "path": args.events_file, "line_count": source.line_count}
        elif isinstance(source, ev.KafkaEventSource):
            report["source"] = {"type": "kafka", "topic": args.kafka_topic, "offsets": source.offsets}
        if bucket:
            report = _persist_report(client, bucket, key, report, window, version)
    text = prometheus.render(report)
    for target, content in ((args.report_out, json.dumps(report, indent=2, sort_keys=True) + "\n"), (args.prom_file, text)):
        Path(target).parent.mkdir(parents=True, exist_ok=True)
        Path(target).write_text(content, encoding="utf-8")
    sink_failures: list[str] = []
    published = None
    if publish_clickhouse and writer is None and not os.getenv("CLICKHOUSE_WRITER_USER"):
        # The writer Secret is optional in the CronJob: without it publication is off, not failed.
        logger.warning("ClickHouse writer credentials are not set; skipping publication",
                       event="model.monitoring_publish_skipped")
    elif publish_clickhouse:
        # A ClickHouse failure is logged, the JSON and Prometheus outputs stand, and the run exits non-zero.
        try:
            published = publish.publish(report, score_spec, writer or _clickhouse_writer())
        except Exception as exc:
            sink_failures.append("clickhouse")
            logger.warning("ClickHouse publish failed", event="model.monitoring_publish_failed", error=repr(exc)[:200])
    if args.pushgateway_url:
        try:
            _push(args.pushgateway_url, text)
        except OSError as exc:
            sink_failures.append("pushgateway")
            logger.warning("Pushgateway unreachable", event="model.monitoring_push_failed", error=repr(exc)[:200])
    top = report["csi"].get("ranked", [])[:5]
    logger.info(
        "Model monitoring report",
        event="model.monitoring",
        model_version=version,
        **{k: report[k] for k in LOG_FIELDS},
        csi_status=report["csi"]["status"],
        csi_top=[{"feature": r["feature"], "csi": r["csi"], "status": r["status"]} for r in top],
        report_uri=durable_report,
        published_rows=published,
        sink_failures=sink_failures,
    )
    report["sink_failures"] = sink_failures
    return report


def main(argv=None) -> int:
    from observability import configure_logging

    configure_logging(service="model-monitoring", component="monitoring")
    try:
        report = run(build_parser().parse_args(argv))
        if report.get("sink_failures"):
            logger.error("Monitoring report written but a sink failed", event="model.monitoring_sink_failed",
                         sinks=report["sink_failures"])
            return 2
    except Exception as exc:
        logger.error("Monitoring job failed", event="model.monitoring_failed", error=repr(exc)[:300])
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
