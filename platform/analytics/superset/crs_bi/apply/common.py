"""Shared helpers: logging, lookup by stable uuid, the two database connections and dataset registration."""

import os

from ..contract import CH, OPS
from ..spec import stable_uuid

DATABASES = {OPS: ("CRS operations", "CRS_OPS_URI"), CH: ("CRS reporting", "CRS_CLICKHOUSE_URI")}


def log(msg):
    print(f"[provision] {msg}", flush=True)


def by_uuid_or(model, uid, **lookup):
    from superset.extensions import db

    row = db.session.query(model).filter_by(uuid=uid).one_or_none()
    if row is None:
        row = db.session.query(model).filter_by(**lookup).one_or_none()
    return row


def connect(kind):
    from superset.extensions import db
    from superset.models.core import Database

    name, env = DATABASES[kind]
    uid = stable_uuid("database", kind)
    database = by_uuid_or(Database, uid, database_name=name)
    if database is None:
        database = Database(database_name=name)
        db.session.add(database)
    database.uuid = uid
    database.database_name = name
    database.set_sqlalchemy_uri(os.environ[env])
    database.expose_in_sqllab = False          # SQL Lab only exists for Admin, and not on these connections
    database.allow_file_upload = False
    database.allow_ctas = database.allow_cvas = database.allow_dml = False
    database.allow_run_async = False
    db.session.flush()
    return database


def register_dataset(spec, databases):
    from superset.connectors.sqla.models import SqlaTable
    from superset.extensions import db

    uid = stable_uuid("dataset", spec.key)
    database = databases[spec.database]
    dataset = by_uuid_or(SqlaTable, uid, database_id=database.id, schema=spec.schema, table_name=spec.table)
    if dataset is None:
        dataset = SqlaTable(database=database, table_name=spec.table, schema=spec.schema)
        db.session.add(dataset)
    dataset.uuid = uid
    dataset.sql = None  # Reflect the physical schema even when the virtual query returns no rows.
    try:
        db.session.flush()
        dataset.fetch_metadata()
    except Exception as exc:  # table not there yet
        db.session.rollback()
        if spec.optional:
            log(f"skip optional dataset {spec.schema}.{spec.table}: {type(exc).__name__}")
            return None
        raise
    dataset.sql = spec.virtual_sql
    # Columns that exist only in the virtual query are not in the reflected physical table; declare them.
    from superset.connectors.sqla.models import TableColumn

    present = {column.column_name for column in dataset.columns}
    for col in spec.columns:
        if col.name not in present:
            dataset.columns.append(TableColumn(column_name=col.name, type=col.type, is_dttm=col.dttm))
    dttm = {c.name for c in spec.columns if c.dttm}
    for column in dataset.columns:
        column.is_dttm = column.column_name in dttm
        column.filterable = True
        column.groupby = True
    dataset.main_dttm_col = spec.main_dttm
    dataset.cache_timeout = 60
    db.session.flush()
    return dataset
