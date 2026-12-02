"""
Async-ish client for querying bureau data from ClickHouse.

Exposes high-level helpers to fetch bureau and bureau_balance data by loan ID
(sk_id_curr) and returns JSON-serializable structures. Uses clickhouse-connect
under the hood and wraps calls with asyncio.to_thread to keep async signatures.
"""

from contextlib import contextmanager
from typing import Any, Dict, List, Optional
import asyncio
import os
import queue
import threading

from loguru import logger
import clickhouse_connect

from core.config import settings


_pool = None
_pool_lock = threading.Lock()
_schema_cache: Dict[str, List[str]] = {}

POOL_SIZE = int(os.getenv("CH_BUREAU_POOL_SIZE", "20"))
CONNECT_TIMEOUT_S = float(os.getenv("CH_BUREAU_CONNECT_TIMEOUT", "2"))
QUERY_TIMEOUT_S = float(os.getenv("CH_BUREAU_QUERY_TIMEOUT", "10"))
BORROW_TIMEOUT_S = float(os.getenv("CH_BUREAU_BORROW_TIMEOUT", "5"))


def _init_pool():
    global _pool
    if _pool is not None:
        return
    with _pool_lock:
        if _pool is not None:
            return
        pool: queue.Queue = queue.Queue(maxsize=POOL_SIZE)
        try:
            for _ in range(POOL_SIZE):
                pool.put(
                    clickhouse_connect.get_client(
                        host=settings.clickhouse_host,
                        port=settings.clickhouse_port,
                        username=settings.clickhouse_user,
                        password=settings.clickhouse_password.get_secret_value() if settings.clickhouse_password else "",
                        database=settings.clickhouse_db_external,
                        connect_timeout=CONNECT_TIMEOUT_S,
                        send_receive_timeout=QUERY_TIMEOUT_S,
                    )
                )
        except Exception:
            while not pool.empty():
                client = pool.get_nowait()
                try:
                    client.close()
                except Exception:
                    pass
            raise
        _pool = pool
    logger.info(
        f"CH Bureau pool initialized: size={POOL_SIZE} "
        f"host={settings.clickhouse_host}:{settings.clickhouse_port} db={settings.clickhouse_db_external}"
    )


@contextmanager
def _borrow_client():
    _init_pool()
    try:
        client = _pool.get(timeout=BORROW_TIMEOUT_S)
    except queue.Empty:
        raise TimeoutError("No bureau connection free") from None
    try:
        yield client
    finally:
        _pool.put(client)


def _query(sql: str, parameters: Optional[Dict[str, Any]] = None):
    with _borrow_client() as client:
        if parameters is None:
            return client.query(sql)
        return client.query(sql, parameters=parameters)


def _query_dicts(sql: str, parameters: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    result = _query(sql, parameters)
    lower_cols = [column.lower() for column in result.column_names]
    return [dict(zip(lower_cols, row)) for row in result.result_rows]


def get_table_columns(table: str) -> List[str]:
    """Return all source columns so explicit SELECT lists preserve the output schema."""
    if table in _schema_cache:
        return _schema_cache[table]
    result = _query(
        "SELECT name FROM system.columns "
        "WHERE database = {database:String} AND table = {table:String} ORDER BY position",
        {"database": settings.clickhouse_db_external, "table": table},
    )
    columns = [str(row[0]) for row in result.result_rows]
    if columns:
        _schema_cache[table] = columns
    return columns


def _select_list(table: str) -> str:
    columns = get_table_columns(table)
    if not columns:
        raise RuntimeError(f"ClickHouse table {table} has no columns")
    return ", ".join(f"`{column.replace('`', '``')}`" for column in columns)


async def fetch_bureau_by_loan_id(sk_id_curr: int) -> Dict[str, Any]:
    """Fetch bureau records and their balances for a given sk_id_curr (loan id).

    Returns a structure with two lists: bureau and bureau_balance.
    """
    logger.bind(event="bureau_query").info({"sk_id_curr": sk_id_curr})

    # Bureau rows
    bureau_columns = await asyncio.to_thread(_select_list, "bureau")
    bureau_sql = (
        f"SELECT {bureau_columns} FROM {settings.clickhouse_db_external}.bureau "
        "WHERE SK_ID_CURR = {sk_id_curr:Int256} ORDER BY SK_ID_BUREAU"
    )
    bureau_rows: List[Dict[str, Any]] = await asyncio.to_thread(
        _query_dicts, bureau_sql, {"sk_id_curr": int(sk_id_curr)}
    )

    # Collect sk_id_bureau to fetch balances
    bureau_ids = [row.get("sk_id_bureau") for row in bureau_rows if row.get("sk_id_bureau") is not None]
    balance_rows: List[Dict[str, Any]] = []
    if bureau_ids:
        balance_columns = await asyncio.to_thread(_select_list, "bureau_balance")
        balance_sql = (
            f"SELECT {balance_columns} FROM {settings.clickhouse_db_external}.bureau_balance "
            "WHERE SK_ID_BUREAU IN {bureau_ids:Array(Int64)} ORDER BY SK_ID_BUREAU, MONTHS_BALANCE"
        )
        balance_rows = await asyncio.to_thread(
            _query_dicts, balance_sql, {"bureau_ids": [int(value) for value in bureau_ids]}
        )

    return {
        "sk_id_curr": sk_id_curr,
        "bureau": bureau_rows,
        "bureau_balance": balance_rows,
    }


async def fetch_external_scores(sk_id_curr: int) -> Dict[str, Any]:
    """Fetch normalized external scores for a given sk_id_curr from external_score table.

    If not found, returns an empty dict.
    """
    score_columns = await asyncio.to_thread(_select_list, "external_score")
    sql = (
        f"SELECT {score_columns} FROM {settings.clickhouse_db_external}.external_score "
        "WHERE SK_ID_CURR = {sk_id_curr:Int256} LIMIT 1"
    )
    rows = await asyncio.to_thread(_query_dicts, sql, {"sk_id_curr": int(sk_id_curr)})
    return rows[0] if rows else {}


def list_bureau_applicants() -> List[int]:
    """Sorted SK_ID_CURR of every applicant that has at least one bureau record (lab simulation only; blocking)."""
    result = _query(f"SELECT DISTINCT SK_ID_CURR FROM {settings.clickhouse_db_external}.bureau ORDER BY SK_ID_CURR")
    return [int(row[0]) for row in result.result_rows]
