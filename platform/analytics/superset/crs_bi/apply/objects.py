"""Charts and dashboards, each found by its stable uuid so a rename updates in place."""

import json
import os
from pathlib import Path

from .. import palette
from .common import by_uuid_or, log
from .layout import native_filters, positions

CSS_PATH = Path(os.environ.get("CRS_DASHBOARD_CSS", "/app/crs/dashboard.css"))


def _chart(spec, dataset):
    from superset.extensions import db
    from superset.models.slice import Slice

    chart = by_uuid_or(Slice, spec.uuid, slice_name=spec.title, datasource_id=dataset.id)
    if chart is None:
        chart = Slice()
        db.session.add(chart)
    chart.uuid = spec.uuid
    chart.slice_name = spec.title
    chart.viz_type = spec.viz
    chart.datasource_id = dataset.id
    chart.datasource_type = "table"
    chart.datasource_name = dataset.datasource_name
    params = {**spec.params, "datasource": f"{dataset.id}__table", "viz_type": spec.viz, "slice_id": None}
    if dataset.main_dttm_col and not params.get("granularity_sqla"):
        # Charts without a time x-axis (KPI tiles, tables) only follow the dashboard's date filter through this.
        params["granularity_sqla"] = dataset.main_dttm_col
    chart.params = json.dumps(params)
    chart.query_context = None
    db.session.flush()
    return chart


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

    row = by_uuid_or(Dashboard, dash.uuid, slug=dash.slug)
    if row is None:
        row = Dashboard()
        db.session.add(row)
    row.uuid = dash.uuid
    row.slug = dash.slug
    row.dashboard_title = dash.title
    row.published = True
    row.css = CSS_PATH.read_text()
    row.slices = list(charts.values())
    row.position_json = json.dumps(positions(dash, charts, datasets))
    row.json_metadata = json.dumps({
        "color_scheme": palette.SCHEME_ID, "label_colors": palette.LABEL_COLORS, "shared_label_colors": {},
        "refresh_frequency": 0, "expanded_slices": {}, "timed_refresh_immune_slices": [],
        "cross_filters_enabled": False, "filter_bar_orientation": "HORIZONTAL",
        "native_filter_configuration": native_filters(dash, datasets),
    })
    row.roles = [r for r in (sm.find_role(n) for n in dash.roles) if r is not None]
    db.session.flush()
    log(f"dashboard {dash.slug}: {len(charts)} charts")
    return row


# Dashboards this project provisioned earlier and has replaced; provisioning removes them so no role keeps seeing them.
# crs-credit-decisions: the first single-page dashboard, replaced by the four role dashboards (user decision 2026-12-04).
RETIRED_SLUGS = ("crs-credit-decisions",)


def retire_dashboards(current_chart_uuids):
    """Delete each retired dashboard and the charts that belonged only to it (never a chart of a current dashboard)."""
    from superset.extensions import db
    from superset.models.dashboard import Dashboard

    for slug in RETIRED_SLUGS:
        row = db.session.query(Dashboard).filter_by(slug=slug).one_or_none()
        if row is None:
            continue
        orphans = [c for c in row.slices if c.uuid not in current_chart_uuids and len(c.dashboards) == 1]
        row.slices = []
        db.session.flush()
        for chart in orphans:
            db.session.delete(chart)
        db.session.delete(row)
        db.session.flush()
        log(f"retired dashboard {slug} and {len(orphans)} charts only it used")
