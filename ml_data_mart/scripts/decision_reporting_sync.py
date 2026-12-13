"""Incrementally mirror the approved PostgreSQL decision reporting feed."""

from __future__ import annotations

import argparse
import json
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
    "channel",
    "reason_code_list",
    "primary_reason",
    "application_ref",
    "approve_below",
    "reject_above",
    "bureau_segment",
    "feature_coverage",
    "missing_groups",
    "ingested_at",
)
SELECT_COLUMNS = COLUMNS[:-1]
# Columns added by the reporting-views work (migration 013; channel and application_ref from 014; approve_below and reject_above from 016; bureau_segment, feature_coverage and missing_groups from 017). A source without them is still synced: they are NULL / empty.
OPTIONAL_SOURCE_COLUMNS = {
    "channel": "NULL::text",
    "reason_code_list": "NULL::text[]",
    "primary_reason": "NULL::text",
    "application_ref": "NULL::text",
    "approve_below": "NULL::text",
    "reject_above": "NULL::text",
    "bureau_segment": "NULL::text",
    "feature_coverage": "NULL::text",
    "missing_groups": "NULL::text[]",
}
SOURCE_RELATION = "public.decision_reporting_feed"
ARRAY_INDEXES = tuple(SELECT_COLUMNS.index(name) for name in ("reason_code_list", "missing_groups"))
NUMERIC_INDEXES = tuple(SELECT_COLUMNS.index(name) for name in ("score", "threshold", "shadow_score", "shadow_threshold", "approve_below", "reject_above", "feature_coverage"))
# Existing tables get the new columns without a rebuild.
ADD_COLUMNS = (
    "ALTER TABLE application_dwh.decision_reporting_feed ADD COLUMN IF NOT EXISTS channel LowCardinality(Nullable(String))",
    "ALTER TABLE application_dwh.decision_reporting_feed ADD COLUMN IF NOT EXISTS reason_code_list Array(String)",
    "ALTER TABLE application_dwh.decision_reporting_feed ADD COLUMN IF NOT EXISTS primary_reason LowCardinality(Nullable(String))",
    "ALTER TABLE application_dwh.decision_reporting_feed ADD COLUMN IF NOT EXISTS application_ref Nullable(String)",
    "ALTER TABLE application_dwh.decision_reporting_feed ADD COLUMN IF NOT EXISTS approve_below Nullable(Float64)",
    "ALTER TABLE application_dwh.decision_reporting_feed ADD COLUMN IF NOT EXISTS reject_above Nullable(Float64)",
    "ALTER TABLE application_dwh.decision_reporting_feed ADD COLUMN IF NOT EXISTS bureau_segment LowCardinality(Nullable(String))",
    "ALTER TABLE application_dwh.decision_reporting_feed ADD COLUMN IF NOT EXISTS feature_coverage Nullable(Float64)",
    "ALTER TABLE application_dwh.decision_reporting_feed ADD COLUMN IF NOT EXISTS missing_groups Array(String)",
)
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
    channel LowCardinality(Nullable(String)),
    reason_code_list Array(String),
    primary_reason LowCardinality(Nullable(String)),
    application_ref Nullable(String),
    approve_below Nullable(Float64),
    reject_above Nullable(Float64),
    bureau_segment LowCardinality(Nullable(String)),
    feature_coverage Nullable(Float64),
    missing_groups Array(String),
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


def _reason_codes(value) -> list[str]:
    """Reason codes only: a JSON array of short strings. Anything else (free text, objects) is dropped."""
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return []
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, str) and 0 < len(item) <= 64]


def _select_list(cursor) -> str:
    """Column list for the source view; optional columns the source does not have yet become NULL."""
    cursor.execute(
        "SELECT column_name FROM information_schema.columns "
        "WHERE table_schema = 'public' AND table_name = 'decision_reporting_feed'"
    )
    present = {row[0] for row in cursor.fetchall()}
    # information_schema lists only the columns this role may read, so a column that exists without a grant would look
    # absent and be written as NULL. Ask pg_attribute, which lists every column, and refuse instead.
    cursor.execute(
        "SELECT a.attname FROM pg_attribute a WHERE a.attrelid = 'public.decision_reporting_feed'::regclass "
        "AND a.attnum > 0 AND NOT a.attisdropped"
    )
    existing = {row[0] for row in cursor.fetchall()}
    ungranted = sorted(c for c in SELECT_COLUMNS if c in existing and c not in present)
    if ungranted:
        raise RuntimeError(
            "decision_reporting_feed has columns the reader role cannot select: " + ", ".join(ungranted)
            + ". Grant SELECT on them (platform/analytics/data-warehouse/README.md) instead of syncing NULLs."
        )
    return ", ".join(
        column if column in present or column not in OPTIONAL_SOURCE_COLUMNS
        else f"{OPTIONAL_SOURCE_COLUMNS[column]} AS {column}"
        for column in SELECT_COLUMNS
    )


def sync_decision_reporting_feed(pg, ch, *, overlap_rows: int = 1000, batch_size: int = 5000, full_scan: bool = False) -> int:
    """Copy only BI-approved fields from the source view using an ID overlap."""
    if overlap_rows < 0 or batch_size < 1:
        raise ValueError("overlap_rows must be non-negative and batch_size positive")

    ch.command(DDL)
    for statement in ADD_COLUMNS:
        ch.command(statement)
    last_id = int(ch.query(f"SELECT ifNull(max(source_record_id), 0) FROM {TABLE}").result_rows[0][0])
    lower_bound = 0 if full_scan else max(0, last_id - overlap_rows)
    ingested_at = datetime.now(timezone.utc)
    copied = 0

    try:
        with pg.cursor() as cursor:
            cursor.execute("SET TRANSACTION READ ONLY")
            select_list = _select_list(cursor)
            cursor.execute("SELECT COALESCE(MAX(source_record_id), 0) FROM public.decision_reporting_feed")
            high_watermark = int(cursor.fetchone()[0])
            page_after = lower_bound
            while page_after < high_watermark:
                cursor.execute(
                    f"SELECT {select_list} "
                    f"FROM {SOURCE_RELATION} "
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
                    for index in NUMERIC_INDEXES:
                        if values[index] is not None:
                            values[index] = float(values[index])
                    for index in ARRAY_INDEXES:
                        values[index] = _reason_codes(values[index])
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
