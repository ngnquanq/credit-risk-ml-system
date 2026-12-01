"""Incrementally mirror the operational status log into ClickHouse.

The source connection is used only for SELECTs inside a read-only transaction. The
ClickHouse table is append-only at the application level and uses ReplacingMergeTree
on the source primary key so a retry or overlap scan cannot expose duplicate rows.
"""

from __future__ import annotations

import argparse
import json
import logging
import os
from datetime import datetime, timezone
from typing import Any

LOG = logging.getLogger("status_history_sync")
TABLE = "application_dwh.application_status_log"
COLUMNS = (
    "id",
    "event_id",
    "sk_id_curr",
    "status",
    "created_at",
    "created_by",
    "metadata",
    "ingested_at",
)

SOURCE_COLUMNS = ("id", "event_id", "sk_id_curr", "status", "created_at", "created_by", "metadata")


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


def _json_text(value: Any) -> str:
    if value is None:
        return "{}"
    if isinstance(value, str):
        return value
    return json.dumps(value, separators=(",", ":"), sort_keys=True, default=str)


def _build_clients():
    import clickhouse_connect
    import psycopg

    dsn = os.environ["POSTGRES_STATUS_DSN"]
    pg = psycopg.connect(dsn, autocommit=False)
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


def sync_status_history(
    pg, ch, *, overlap_rows: int = 1000, batch_size: int = 5000, full_scan: bool = False
) -> int:
    """Copy new rows, re-reading a bounded source-ID overlap for late commits.

    ReplacingMergeTree makes this at-least-once transfer idempotent by ``id``.
    The operational source enforces uniqueness for each non-null event_id; mart
    queries still deduplicate by event_id to handle legacy rows with null keys.
    """
    if overlap_rows < 0 or batch_size < 1:
        raise ValueError("overlap_rows must be non-negative and batch_size positive")

    last_id = int(ch.query(f"SELECT ifNull(max(id), 0) FROM {TABLE}").result_rows[0][0])
    lower_bound = 0 if full_scan else max(0, last_id - overlap_rows)
    ingested_at = _utc_now()
    copied = 0

    try:
        with pg.cursor() as cursor:
            cursor.execute("SET TRANSACTION READ ONLY")
            cursor.execute("SELECT COALESCE(MAX(id), 0) FROM public.application_status_log")
            high_watermark = int(cursor.fetchone()[0])
            page_after = lower_bound

            while page_after < high_watermark:
                cursor.execute(
                    """
                    SELECT id, event_id, sk_id_curr, status, created_at, created_by, metadata
                    FROM public.application_status_log
                    WHERE id > %s AND id <= %s
                    ORDER BY id
                    LIMIT %s
                    """,
                    (page_after, high_watermark, batch_size),
                )
                rows = cursor.fetchall()
                if not rows:
                    break

                payload = []
                for row in rows:
                    source = dict(zip(SOURCE_COLUMNS, row, strict=True))
                    created_at = source["created_at"]
                    if created_at.tzinfo is None:
                        created_at = created_at.replace(tzinfo=timezone.utc)
                    else:
                        created_at = created_at.astimezone(timezone.utc)
                    payload.append(
                        [
                            int(source["id"]),
                            source["event_id"],
                            source["sk_id_curr"],
                            source["status"],
                            created_at,
                            source["created_by"],
                            _json_text(source["metadata"]),
                            ingested_at,
                        ]
                    )
                ch.insert(TABLE, payload, column_names=COLUMNS)
                page_after = int(rows[-1][0])
                copied += len(rows)

        pg.commit()
    except Exception:
        pg.rollback()
        raise

    LOG.info(
        "status history sync complete rows_written=%d source_high_watermark=%d overlap_start=%d",
        copied,
        high_watermark,
        lower_bound,
    )
    return copied


def main() -> int:
    logging.basicConfig(level=os.getenv("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(message)s")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--full-scan", action="store_true", help="reconcile the full append-only source history")
    args = parser.parse_args()
    overlap_rows = int(os.getenv("STATUS_HISTORY_OVERLAP_ROWS", "1000"))
    batch_size = int(os.getenv("STATUS_HISTORY_BATCH_SIZE", "5000"))
    pg, ch = _build_clients()
    try:
        sync_status_history(pg, ch, overlap_rows=overlap_rows, batch_size=batch_size, full_scan=args.full_scan)
    finally:
        pg.close()
        ch.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
