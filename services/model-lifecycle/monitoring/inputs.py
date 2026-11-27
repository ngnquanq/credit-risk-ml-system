"""Raw model inputs for scored applications, needed for CSI because decision events do not carry them.

``InputReader`` is the seam. :class:`ClickHouseInputReader` reads the warehouse marts (``application_mart``);
:class:`InMemoryInputReader` is the test double.

What ClickHouse can and cannot give: ``mart_application`` holds the application-level inputs and
``mart_bureau_features`` the bureau aggregates, both keyed by ``SK_ID_CURR``. Other model inputs (for example previous
application aggregates that only exist in Feast) are not found, and the report lists them as unavailable for CSI instead
of guessing. The mart holds the current value, not the value as at decision time; for a static dataset these coincide,
for a live one a restated value would show up as drift that did not happen at scoring.
"""

from __future__ import annotations

from typing import Mapping, Optional, Protocol, Sequence

import pandas as pd

DEFAULT_DATABASE = "application_mart"
DEFAULT_TABLES = ("mart_application", "mart_bureau_features")
_KEY = "SK_ID_CURR"
_CHUNK = 5000


class InputReader(Protocol):
    def read(self, sk_ids: Sequence[str], columns: Sequence[str]) -> pd.DataFrame:
        """Rows for ``sk_ids`` with the subset of ``columns`` this reader can supply (model column names)."""
        ...


class InMemoryInputReader:
    def __init__(self, frame: pd.DataFrame, key: str = _KEY):
        self._frame, self._key = frame, key

    def read(self, sk_ids: Sequence[str], columns: Sequence[str]) -> pd.DataFrame:
        wanted = {str(i) for i in sk_ids}
        frame = self._frame[self._frame[self._key].astype(str).isin(wanted)]
        present = [c for c in columns if c in frame.columns]
        return frame[present].reset_index(drop=True)


class ClickHouseInputReader:
    """``client`` is a ``clickhouse_connect`` client (``query_df``). Read-only SELECTs only."""

    def __init__(self, client, database: str = DEFAULT_DATABASE, tables: Sequence[str] = DEFAULT_TABLES):
        self._client, self._database, self._tables = client, database, tuple(tables)
        self._schema: Optional[Mapping[str, "list[str]"]] = None

    def _columns(self) -> Mapping[str, "list[str]"]:
        if self._schema is None:
            frame = self._client.query_df(
                "SELECT table, name FROM system.columns WHERE database = {db:String} AND has({tables:Array(String)}, table)",
                parameters={"db": self._database, "tables": list(self._tables)},
            )
            schema: "dict[str, list[str]]" = {t: [] for t in self._tables}
            for table, name in zip(frame["table"], frame["name"]):
                schema[table].append(name)
            self._schema = schema
        return self._schema

    def read(self, sk_ids: Sequence[str], columns: Sequence[str]) -> pd.DataFrame:
        by_upper = {c.upper(): c for c in columns}
        ids = [int(i) for i in sk_ids if str(i).isdigit()]
        parts: "list[pd.DataFrame]" = []
        served: "set[str]" = set()
        for table, names in self._columns().items():
            pick = [n for n in names if n.upper() in by_upper and n.upper() != _KEY and by_upper[n.upper()] not in served]
            if not pick or _KEY not in names:
                continue
            frames = []
            for start in range(0, len(ids), _CHUNK):
                # has() with a bound array: an exact match on a few thousand ids per query, no string building.
                frames.append(
                    self._client.query_df(
                        f"SELECT {_KEY}, " + ", ".join(f"`{n}`" for n in pick)
                        + f" FROM `{self._database}`.`{table}` WHERE has({{ids:Array(Int64)}}, toInt64({_KEY}))",
                        parameters={"ids": ids[start:start + _CHUNK]},
                    )
                )
            if not frames:
                continue
            part = pd.concat(frames, ignore_index=True)
            if _KEY not in part.columns:  # no applicant of this window is in the mart: an empty result has no columns
                continue
            part = part.drop_duplicates(subset=_KEY).set_index(_KEY)
            part = part.rename(columns={n: by_upper[n.upper()] for n in pick})
            served.update(part.columns)
            parts.append(part)
        if not parts:
            return pd.DataFrame()
        return pd.concat(parts, axis=1).reset_index(drop=True)
