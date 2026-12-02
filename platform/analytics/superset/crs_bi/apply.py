"""Write the specs into Superset. Idempotent: every object is found by its stable uuid, so renaming a chart,
dashboard or dataset updates it in place instead of creating a duplicate. Run inside the Superset image."""

import json
import os
import sys
from pathlib import Path

from . import access, palette
from .contract import CH, DATASETS, OPS
from .dashboards import ALL
from .spec import stable_uuid

CSS_PATH = Path(os.environ.get("CRS_DASHBOARD_CSS", "/app/crs/dashboard.css"))
DATABASES = {OPS: ("CRS operations", "CRS_OPS_URI"), CH: ("CRS reporting", "CRS_CLICKHOUSE_URI")}


def log(msg):
    print(f"[provision] {msg}", flush=True)


def _by_uuid_or(model, uid, **lookup):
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
    database = _by_uuid_or(Database, uid, database_name=name)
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
    dataset = _by_uuid_or(SqlaTable, uid, database_id=database.id, schema=spec.schema, table_name=spec.table)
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
    dttm = {c.name for c in spec.columns if c.dttm}
    for column in dataset.columns:
        column.is_dttm = column.column_name in dttm
        column.filterable = True
        column.groupby = True
    dataset.main_dttm_col = spec.main_dttm
    dataset.cache_timeout = 60
    db.session.flush()
    return dataset


def _native_filters(dash, datasets):
    out = []
    for f in dash.filters:
        fid = "NATIVE_FILTER-" + stable_uuid("filter", dash.key, f.key)[:12]
        base = {"id": fid, "name": f.name, "description": "", "cascadeParentIds": [], "type": "NATIVE_FILTER",
                "scope": {"rootPath": ["ROOT_ID"], "excluded": []}}
        if f.kind == "time":
            out.append({**base, "filterType": "filter_time", "targets": [{}], "controlValues": {},
                        "defaultDataMask": {"filterState": {"value": f.default},
                                            "extraFormData": {"time_range": f.default}}})
            continue
        present = [k for k in f.datasets if datasets.get(k) is not None]
        if not present:
            continue
        out.append({**base, "filterType": "filter_select",
                    "targets": [{"datasetId": datasets[present[0]].id, "column": {"name": f.column}}],
                    "controlValues": {"enableEmptyFilter": False, "defaultToFirstItem": False, "multiSelect": True,
                                      "searchAllOptions": False, "inverseSelection": False},
                    "defaultDataMask": {"filterState": {}, "extraFormData": {}}})
    return out


def _chart(spec, dataset):
    from superset.extensions import db
    from superset.models.slice import Slice

    chart = _by_uuid_or(Slice, spec.uuid, slice_name=spec.title, datasource_id=dataset.id)
    if chart is None:
        chart = Slice()
        db.session.add(chart)
    chart.uuid = spec.uuid
    chart.slice_name = spec.title
    chart.viz_type = spec.viz
    chart.datasource_id = dataset.id
    chart.datasource_type = "table"
    chart.datasource_name = dataset.datasource_name
    chart.params = json.dumps({**spec.params, "datasource": f"{dataset.id}__table", "viz_type": spec.viz,
                               "slice_id": None})
    chart.query_context = None
    db.session.flush()
    return chart


def _layout(dash, charts, datasets):
    """Header, then one grid ROW per spec row. Heights are in grid units (about 8 px)."""
    positions = {
        "DASHBOARD_VERSION_KEY": "v2",
        "ROOT_ID": {"id": "ROOT_ID", "type": "ROOT", "children": ["GRID_ID"]},
        "GRID_ID": {"id": "GRID_ID", "type": "GRID", "parents": ["ROOT_ID"], "children": []},
        "HEADER_ID": {"id": "HEADER_ID", "type": "HEADER", "meta": {"text": dash.title}},
    }
    rows = [[_header(dash)]] + dash.rows
    for r, items in enumerate(rows):
        row_id = f"ROW-{r}"
        positions["GRID_ID"]["children"].append(row_id)
        positions[row_id] = {"id": row_id, "type": "ROW", "parents": ["ROOT_ID", "GRID_ID"], "children": [],
                             "meta": {"background": "BACKGROUND_TRANSPARENT"}}
        for item in items:
            if hasattr(item, "code"):
                key = f"MARKDOWN-{dash.key}-{item.key}"
                meta = {"width": item.width, "height": item.height, "code": item.code}
                kind = "MARKDOWN"
            else:
                if item.key not in charts:
                    continue
                chart = charts[item.key]
                key = f"CHART-{item.key}"
                meta = {"width": item.width, "height": item.height, "chartId": chart.id, "sliceName": item.title,
                        "uuid": item.uuid}
                kind = "CHART"
            positions[row_id]["children"].append(key)
            positions[key] = {"id": key, "type": kind, "children": [], "meta": meta,
                              "parents": ["ROOT_ID", "GRID_ID", row_id]}
    return positions


NAV = (("crs-credit-operations", "Credit operations"), ("crs-risk-policy", "Risk and policy"),
       ("crs-model-stability", "Model stability"), ("crs-governance", "Governance"))
LOGO = ('<svg width="26" height="26" viewBox="0 0 28 28" aria-hidden="true"><rect width="28" height="28" rx="8" '
        'fill="#C8102E"></rect><path d="M8 18 L13 10 L16 15 L20 9" stroke="#FFFFFF" stroke-width="2.4" fill="none" '
        'stroke-linecap="round" stroke-linejoin="round"></path></svg>')


class _Header:
    """The artboards' page header: brand, links between the four dashboards, title and the one-line question."""

    def __init__(self, dash):
        self.key, self.width, self.height = "header", 12, 16
        current = " crs-nav-current"  # on a span: the sanitizer drops class names on <a>
        links = "".join(
            f'<a href="/superset/dashboard/{slug}/"><span class="crs-nav-link{current if slug == dash.slug else ""}">'
            f'{title}</span></a>'
            for slug, title in NAV)
        self.code = (f'<div class="crs-header"><div class="crs-brand">{LOGO}<span>CRS Lending · Analytics</span>'
                     f'<div class="crs-nav">{links}</div></div>'
                     f'<h1>{dash.title}</h1><p>{dash.question}</p></div>')


def _header(dash):
    return _Header(dash)


def apply_dashboard(dash, datasets, sm):
    from superset.extensions import db
    from superset.models.dashboard import Dashboard

    charts = {}
    for spec in dash.charts():
        dataset = datasets.get(spec.dataset)
        if dataset is None:
            log(f"{dash.key}: skip chart {spec.key} (dataset {spec.dataset} missing)")
            continue
        charts[spec.key] = _chart(spec, dataset)

    row = _by_uuid_or(Dashboard, dash.uuid, slug=dash.slug)
    if row is None:
        row = Dashboard()
        db.session.add(row)
    row.uuid = dash.uuid
    row.slug = dash.slug
    row.dashboard_title = dash.title
    row.published = True
    row.css = CSS_PATH.read_text()
    row.slices = list(charts.values())
    row.position_json = json.dumps(_layout(dash, charts, datasets))
    row.json_metadata = json.dumps({
        "color_scheme": palette.SCHEME_ID, "label_colors": palette.LABEL_COLORS, "shared_label_colors": {},
        "refresh_frequency": 0, "expanded_slices": {}, "timed_refresh_immune_slices": [],
        "cross_filters_enabled": False, "filter_bar_orientation": "HORIZONTAL",
        "native_filter_configuration": _native_filters(dash, datasets),
    })
    row.roles = [r for r in (sm.find_role(n) for n in dash.roles) if r is not None]
    db.session.flush()
    log(f"dashboard {dash.slug}: {len(charts)} charts")
    return row


def _pv(sm, permission, view):
    return sm.find_permission_view_menu(permission.replace(" ", "_"), view)


def apply_roles(sm, datasets):
    for name in (access.NO_ACCESS_ROLE, *access.CRS_ROLES):
        if sm.find_role(name) is None:
            sm.add_role(name)
    for name in (access.NO_ACCESS_ROLE, *access.CRS_ROLES):
        role = sm.find_role(name)
        role.permissions = []
        if name == access.NO_ACCESS_ROLE:
            continue
        for permission, view in access.VIEWER_PERMISSIONS:
            pv = _pv(sm, permission, view)
            if pv is None:
                log(f"permission not found, skipped: {permission} on {view}")
                continue
            sm.add_permission_role(role, pv)
        for key in access.role_datasets(name):
            dataset = datasets.get(key)
            if dataset is None:
                continue
            perm = dataset.get_perm()
            pv = sm.find_permission_view_menu("datasource_access", perm) or \
                sm.add_permission_view_menu("datasource_access", perm)
            sm.add_permission_role(role, pv)
    log("roles: " + ", ".join(access.CRS_ROLES))


def apply_rls(datasets):
    from superset.connectors.sqla.models import RowLevelSecurityFilter
    from superset.extensions import db

    spec = access.RLS_BRANCH
    rls = db.session.query(RowLevelSecurityFilter).filter_by(name=spec["name"]).one_or_none()
    if rls is None:
        rls = RowLevelSecurityFilter(name=spec["name"])
        db.session.add(rls)
    rls.filter_type, rls.clause = spec["filter_type"], spec["clause"]
    rls.tables = [datasets[k] for k in spec["tables"] if datasets.get(k) is not None]
    rls.roles = []   # prepared, applies to nobody
    db.session.flush()


def provision():
    from superset.extensions import db, security_manager

    databases = {kind: connect(kind) for kind in (OPS, CH)}
    datasets = {key: register_dataset(spec, databases) for key, spec in DATASETS.items()}
    db.session.commit()
    apply_roles(security_manager, datasets)
    db.session.commit()
    for dash in ALL:
        apply_dashboard(dash, datasets, security_manager)
    apply_rls(datasets)
    db.session.commit()
    log("done")


def main():
    from superset.app import create_app

    with create_app().app_context():
        provision()


if __name__ == "__main__":
    sys.exit(main())
