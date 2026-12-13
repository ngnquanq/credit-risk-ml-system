"""register_dataset must declare the columns that exist only in the virtual query (the governance model_versions mart)."""

import importlib
import sys
import types
from pathlib import Path

SUPERSET_ROOT = Path(__file__).resolve().parents[3] / "platform/analytics/superset"


class _Column:
    def __init__(self, column_name, type=None, is_dttm=False):
        self.column_name, self.type, self.is_dttm = column_name, type, is_dttm


class _Table:
    def __init__(self, database=None, table_name=None, schema=None):
        self.columns = [_Column("model_version"), _Column("auc")]
        self.sql = None
        self.fetch_metadata = lambda: None


class _Query:
    def filter_by(self, **_):
        return self

    def one_or_none(self):
        return None


def test_virtual_only_columns_are_declared_after_the_virtual_sql_is_set(monkeypatch):
    session = types.SimpleNamespace(query=lambda _model: _Query(), add=lambda _row: None, flush=lambda: None,
                                    rollback=lambda: None)
    modules = {
        "superset": types.ModuleType("superset"),
        "superset.connectors": types.ModuleType("superset.connectors"),
        "superset.connectors.sqla": types.ModuleType("superset.connectors.sqla"),
        "superset.connectors.sqla.models": types.SimpleNamespace(SqlaTable=_Table, TableColumn=_Column),
        "superset.extensions": types.SimpleNamespace(db=types.SimpleNamespace(session=session)),
    }
    for name, module in modules.items():
        monkeypatch.setitem(sys.modules, name, module)
    monkeypatch.syspath_prepend(str(SUPERSET_ROOT))
    for name in [m for m in sys.modules if m == "crs_bi" or m.startswith("crs_bi.")]:
        monkeypatch.delitem(sys.modules, name)
    contract = importlib.import_module("crs_bi.contract")
    common = importlib.import_module("crs_bi.apply.common")

    spec = contract.DATASETS["model_versions"]
    dataset = common.register_dataset(spec, {spec.database: types.SimpleNamespace(id=1)})

    names = {column.column_name for column in dataset.columns}
    assert {"activated_at", "requested_champion", "requested_challenger"} <= names
    assert next(c for c in dataset.columns if c.column_name == "activated_at").type == "TIMESTAMP"
