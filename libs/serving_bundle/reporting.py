"""Insert rows into ``model_monitoring.*`` over the ClickHouse HTTP interface.

The writer user ``model_monitoring_writer`` holds INSERT only on that database (no SELECT, no SHOW), so a driver
that describes the table first would be refused. ``INSERT ... FORMAT JSONEachRow`` needs nothing else. Tables are
ReplacingMergeTree, so a re-run of a job inserts the same keys again and the newest row wins.
"""

from __future__ import annotations

import base64
from http.client import HTTPConnection, HTTPSConnection
import json
import re
from typing import Any, Mapping, Sequence
from urllib.parse import quote, urlsplit

DATABASE = "model_monitoring"
_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


class WriteError(RuntimeError):
    pass


class ClickHouseWriter:
    def __init__(self, url: str, user: str, password: str, *, timeout: float = 30.0, connection_factory=None):
        endpoint = urlsplit(url)
        if endpoint.scheme not in {"http", "https"} or not endpoint.hostname:
            raise ValueError("ClickHouse URL must be an http(s) base URL")
        self._endpoint, self._timeout = endpoint, timeout
        token = base64.b64encode(f"{user}:{password}".encode()).decode()
        self._headers = {"Authorization": f"Basic {token}", "Content-Type": "application/json"}
        self._factory = connection_factory or (HTTPSConnection if endpoint.scheme == "https" else HTTPConnection)

    def insert(self, table: str, rows: Sequence[Mapping[str, Any]]) -> int:
        if not _IDENT.match(table):
            raise ValueError(f"bad table name {table!r}")
        if not rows:
            return 0
        body = "\n".join(json.dumps(row, separators=(",", ":"), default=str, allow_nan=False) for row in rows)
        query = quote(f"INSERT INTO {DATABASE}.{table} FORMAT JSONEachRow")
        connection = self._factory(self._endpoint.hostname, port=self._endpoint.port, timeout=self._timeout)
        try:
            connection.request("POST", f"/?query={query}&date_time_input_format=best_effort", body=body.encode(), headers=self._headers)
            with connection.getresponse() as response:
                detail = response.read(300).decode("utf-8", "replace")
                if not 200 <= response.status < 300:
                    raise WriteError(f"ClickHouse refused the insert into {table}: HTTP {response.status} {detail}")
        finally:
            connection.close()
        return len(rows)


def range_labels(edges: Sequence[float]) -> list[str]:
    """``score_range`` of each bin of right-closed edges: ``<= e1``, ``e1 - e2``, ..., ``> en`` (P(default))."""
    labels = []
    for index in range(len(edges) + 1):
        if index == 0:
            labels.append(f"<= {edges[0]:.3f}" if edges else "all")
        elif index == len(edges):
            labels.append(f"> {edges[-1]:.3f}")
        else:
            labels.append(f"{edges[index - 1]:.3f} - {edges[index]:.3f}")
    return labels
