"""Provision the native lab dashboard. Run inside the pinned Superset image."""

import json
import os
from pathlib import Path

from superset.app import create_app
from superset.extensions import db


MARTS = ("mart_status_history_daily", "mart_decision_reporting_daily")
SLUG = "crs-credit-decisions"


def metric(column):
    return {"expressionType": "SQL", "sqlExpression": f"SUM({column})", "label": column}


def connect(name, uri):
    from superset.models.core import Database

    database = db.session.query(Database).filter_by(database_name=name).one_or_none()
    if database is None:
        database = Database(database_name=name)
        db.session.add(database)
    database.set_sqlalchemy_uri(uri)
    database.expose_in_sqllab = False
    db.session.flush()
    return database


def register(database, schema, name):
    from superset.connectors.sqla.models import SqlaTable

    dataset = db.session.query(SqlaTable).filter_by(database_id=database.id, schema=schema, table_name=name).one_or_none()
    if dataset is None:
        dataset = SqlaTable(database=database, table_name=name, schema=schema)
        db.session.add(dataset)
        db.session.flush()
    dataset.fetch_metadata()
    return dataset


def provision():
    from superset.models.dashboard import Dashboard
    from superset.models.slice import Slice

    warehouse = connect("CRS reporting", os.environ["CRS_CLICKHOUSE_URI"])
    operational = connect("CRS operations", os.environ["CRS_OPS_URI"])
    status, decisions = (register(warehouse, "application_mart", name) for name in MARTS)
    submissions = register(operational, "reporting", "submission_daily")
    cards = [
        ("Applications submitted", submissions, "big_number_total", {"metric": metric("submission_count")}),
        ("Status events", status, "big_number_total", {"metric": metric("status_event_count")}),
        ("Decision records", decisions, "big_number_total", {"metric": metric("decision_record_count")}),
        ("Scored records", decisions, "big_number_total", {"metric": metric("scored_record_count")}),
        ("Status by day", status, "table", {
            "groupby": ["status_date", "status"], "metrics": [metric("status_event_count")],
        }),
        ("Decision mix by day", decisions, "table", {
            "groupby": ["recorded_date", "record_kind", "band", "model_version"],
            "metrics": [metric("decision_record_count"), metric("scored_record_count")],
        }),
        ("Submissions by day · ops-db", submissions, "table", {
            "groupby": ["submission_date", "last_submission_at"], "metrics": [metric("submission_count")],
        }),
    ]
    dashboard = db.session.query(Dashboard).filter_by(slug=SLUG).one_or_none()
    if dashboard is None:
        dashboard = Dashboard(slug=SLUG, dashboard_title="CRS Lending · Credit decisions")
        db.session.add(dashboard)
    dashboard.css = Path("/app/crs/dashboard.css").read_text()
    dashboard.published = True
    dashboard.json_metadata = json.dumps({"color_scheme": "crs_lending"})
    rows = ("ROW-NOTES", "ROW-TOTALS", "ROW-DETAIL", "ROW-OPERATIONS")
    positions = {
        "DASHBOARD_VERSION_KEY": "v2",
        "ROOT_ID": {"id": "ROOT_ID", "type": "ROOT", "children": ["GRID_ID"]},
        "GRID_ID": {"id": "GRID_ID", "type": "GRID", "parents": ["ROOT_ID"], "children": list(rows)},
        "HEADER_ID": {"id": "HEADER_ID", "type": "HEADER", "meta": {"text": dashboard.dashboard_title}},
    }
    for row in rows:
        positions[row] = {
            "id": row, "type": "ROW", "parents": ["ROOT_ID", "GRID_ID"], "children": [],
            "meta": {"background": "BACKGROUND_TRANSPARENT"},
        }
    positions["ROW-NOTES"]["children"].append("MARKDOWN-NOTES")
    positions["MARKDOWN-NOTES"] = {
        "id": "MARKDOWN-NOTES", "type": "MARKDOWN", "children": [],
        "parents": ["ROOT_ID", "GRID_ID", "ROW-NOTES"],
        "meta": {"width": 12, "height": 15, "code": (
            "### Decision evidence\n"
            "Compare live ops-db submissions with UTC event volume and scored decision records. Follow up on gaps with the risk "
            "and data platform owners. This view covers the last published aggregates and may lag live scoring.\n\n"
            "One application can contribute multiple status events. These records support operational "
            "monitoring. Cohort conversion, funding and delinquency require separate data."
        )},
    }
    slices = []
    for i, (title, dataset, viz, fields) in enumerate(cards):
        chart = db.session.query(Slice).filter_by(slice_name=title, datasource_id=dataset.id).one_or_none()
        if chart is None:
            chart = Slice(slice_name=title, datasource_id=dataset.id, datasource_type="table", viz_type=viz)
            db.session.add(chart)
        chart.params = json.dumps({
            "datasource": f"{dataset.id}__table", "viz_type": viz,
            "query_mode": "aggregate", "time_range": "No filter", "row_limit": 1000,
            "adhoc_filters": [], "color_scheme": "crs_lending", **fields,
        })
        db.session.flush()
        slices.append(chart)
        row = rows[1 if i < 4 else 2 if i < 6 else 3]
        key = f"CHART-{chart.id}"
        positions[row]["children"].append(key)
        positions[key] = {
            "id": key, "type": "CHART", "children": [], "parents": ["ROOT_ID", "GRID_ID", row],
            "meta": {"chartId": chart.id, "sliceName": title, "width": 3 if i < 4 else 6 if i < 6 else 12,
                     "height": 22 if i < 4 else 50},
        }
    dashboard.slices = slices
    dashboard.position_json = json.dumps(positions)
    db.session.commit()
    print(f"Provisioned {dashboard.url}")


if __name__ == "__main__":
    with create_app().app_context():
        provision()
