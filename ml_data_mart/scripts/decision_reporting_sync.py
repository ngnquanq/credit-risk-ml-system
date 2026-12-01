"""Incrementally mirror the approved PostgreSQL decision reporting feed."""

from __future__ import annotations

import argparse
import logging
import os
from datetime import datetime, timezone

LOG = logging.getLogger("decision_reporting_sync")
TABLE = "application_dwh.decision_reporting_feed"
COLUMNS = (
    "source_record_id",
    "source_event_id",
    "recorded_at",
    "record_kind",
    "recommendation",
    "final_disposition",
    "band",
    "score",
    "model_name",
    "model_version",
    "feature_set_sha256",
    "policy_version",
    "threshold",
    "score_orientation",
    "rollout_assignment",
    "model_decided_at",
    "shadow_model_version",
    "shadow_score",
    "shadow_band",
    "shadow_threshold",
    "shadow_score_orientation",
    "shadow_error",
    "evidence_status",
    "ingested_at",
)
SELECT_COLUMNS = COLUMNS[:-1]
DDL = """
CREATE TABLE IF NOT EXISTS application_dwh.decision_reporting_feed
(
    source_record_id UInt64,
    source_event_id String,
    recorded_at DateTime64(6, 'UTC'),
    record_kind LowCardinality(String),
    recommendation LowCardinality(Nullable(String)),
    final_disposition LowCardinality(Nullable(String)),
    band LowCardinality(Nullable(String)),
    score Nullable(Float64),
    model_name LowCardinality(Nullable(String)),
    model_version Nullable(String),
    feature_set_sha256 Nullable(String),
    policy_version Nullable(String),
    threshold Nullable(Float64),
    score_orientation LowCardinality(Nullable(String)),
    rollout_assignment LowCardinality(Nullable(String)),
    model_decided_at Nullable(String),
    shadow_model_version Nullable(String),
    shadow_score Nullable(Float64),
    shadow_band LowCardinality(Nullable(String)),
    shadow_threshold Nullable(Float64),
    shadow_score_orientation LowCardinality(Nullable(String)),
    shadow_error Nullable(String),
    evidence_status LowCardinality(String),
    ingested_at DateTime64(6, 'UTC')
)
ENGINE = ReplacingMergeTree(ingested_at)
ORDER BY source_record_id
"""


def _build_clients():
    import clickhouse_connect
    import psycopg

    pg = psycopg.connect(os.environ["POSTGRES_STATUS_DSN"], autocommit=False)
    ch = clickhouse_connect.get_client(
        host=os.environ["CLICKHOUSE_HOST"],
        port=int(os.getenv("CLICKHOUSE_PORT", "8123")),
        username=os.getenv("CLICKHOUSE_USER", "default"),
        password=os.getenv("CLICKHOUSE_PASSWORD", ""),
        database="application_dwh",
        connect_timeout=10,
        send_receive_timeout=120,
    )
    return pg, ch


def sync_decision_reporting_feed(pg, ch, *, overlap_rows: int = 1000, batch_size: int = 5000, full_scan: bool = False) -> int:
    """Copy only BI-approved fields from the source view using an ID overlap."""
    if overlap_rows < 0 or batch_size < 1:
        raise ValueError("overlap_rows must be non-negative and batch_size positive")

    ch.command(DDL)
    last_id = int(ch.query(f"SELECT ifNull(max(source_record_id), 0) FROM {TABLE}").result_rows[0][0])
    lower_bound = 0 if full_scan else max(0, last_id - overlap_rows)
    ingested_at = datetime.now(timezone.utc)
    copied = 0

    try:
        with pg.cursor() as cursor:
            cursor.execute("SET TRANSACTION READ ONLY")
            cursor.execute("SELECT COALESCE(MAX(source_record_id), 0) FROM public.decision_reporting_feed")
            high_watermark = int(cursor.fetchone()[0])
            page_after = lower_bound
            while page_after < high_watermark:
                cursor.execute(
                    f"SELECT {', '.join(SELECT_COLUMNS)} "
                    "FROM public.decision_reporting_feed "
                    "WHERE source_record_id > %s AND source_record_id <= %s "
                    "ORDER BY source_record_id LIMIT %s",
                    (page_after, high_watermark, batch_size),
                )
                rows = cursor.fetchall()
                if not rows:
                    break
                payload = []
                for row in rows:
                    values = list(row)
                    for index in (7, 12, 17, 19):
                        if values[index] is not None:
                            values[index] = float(values[index])
                    payload.append(values + [ingested_at])
                ch.insert(TABLE, payload, column_names=COLUMNS)
                page_after = int(rows[-1][0])
                copied += len(rows)
        pg.commit()
    except Exception:
        pg.rollback()
        raise

    LOG.info(
        "decision reporting sync complete rows_written=%d source_high_watermark=%d overlap_start=%d",
        copied,
        high_watermark,
        lower_bound,
    )
    return copied


def main() -> int:
    logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(message)s")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--full-scan", action="store_true", help="reconcile the full append-only decision feed")
    args = parser.parse_args()
    pg, ch = _build_clients()
    try:
        sync_decision_reporting_feed(
            pg,
            ch,
            overlap_rows=int(os.getenv("STATUS_HISTORY_OVERLAP_ROWS", "1000")),
            batch_size=int(os.getenv("STATUS_HISTORY_BATCH_SIZE", "5000")),
            full_scan=args.full_scan,
        )
    finally:
        pg.close()
        ch.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
