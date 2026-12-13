"""Specs and form-data builders. Pure data; `apply.py` turns them into Superset objects."""

import uuid
from dataclasses import dataclass, field

from . import palette

# Every Superset object id is uuid5(NAMESPACE, "<kind>:<key>"), so re-provisioning finds and updates the same object
# instead of creating a duplicate. The namespace is derived from a readable name, not written out as a literal;
# changing the name gives every object a new id (apply/ then adopts the existing objects by slug or name).
NAMESPACE_NAME = "superset.bi.crs-lending"
NAMESPACE = uuid.uuid5(uuid.NAMESPACE_DNS, NAMESPACE_NAME)


def stable_uuid(kind, *parts):
    return str(uuid.uuid5(NAMESPACE, ":".join((kind,) + parts)))


@dataclass
class Chart:
    key: str
    title: str
    dataset: str
    viz: str
    params: dict
    width: int = 4   # of 12 grid columns
    height: int = 30
    dashboard: str = ""

    @property
    def uuid(self):
        return stable_uuid("chart", self.dashboard, self.key)


@dataclass
class Markdown:
    key: str
    code: str
    width: int = 12
    height: int = 10


@dataclass
class NativeFilter:
    key: str
    name: str
    kind: str                 # time | select
    column: str = ""
    datasets: tuple = ()      # datasets that own the column (the first is the filter's target)
    default: object = None
    multi: bool = False


@dataclass
class Dashboard:
    key: str
    title: str
    slug: str
    question: str
    roles: tuple              # Superset role names that may open it
    rows: list = field(default_factory=list)     # list of lists of Chart | Markdown
    filters: list = field(default_factory=list)
    css_class: str = ""

    @property
    def uuid(self):
        return stable_uuid("dashboard", self.key)

    def charts(self):
        return [c for row in self.rows for c in row if isinstance(c, Chart)]

    def dataset_keys(self):
        return sorted({c.dataset for c in self.charts()})


# ---------------------------------------------------------------- expression helpers (valid in PostgreSQL and ClickHouse)
def S(col):
    return f"SUM({col})"


def ratio(num, den, digits=1, scale=100):
    """Rounded percentage of two sums; NULL when the denominator is 0."""
    return f"ROUND({scale}.0 * {num} / nullIf({den}, 0), {digits})"


def metric(label, sql):
    return {"expressionType": "SQL", "sqlExpression": sql, "label": label, "hasCustomLabel": True}


def where(sql):
    return {"expressionType": "SQL", "clause": "WHERE", "sqlExpression": sql}


# Date windows that include today. Superset's "Last week" / "Last month" end at midnight, which hides today's
# applications from an operations dashboard.
LAST_7_DAYS = 'DATEADD(DATETIME("today"), -6, day) : DATEADD(DATETIME("today"), 1, day)'
LAST_30_DAYS = 'DATEADD(DATETIME("today"), -29, day) : DATEADD(DATETIME("today"), 1, day)'

BASE = {"time_range": "No filter", "adhoc_filters": [], "row_limit": 1000, "color_scheme": palette.SCHEME_ID}


def kpi(label, template_body, metrics, filters=()):
    """A tile: label, 26px value, denominator line. Rendered by the handlebars chart so the line is data, not text."""
    html = (
        '<div class="crs-kpi"><div class="crs-kpi-label">' + label + "</div>"
        "{{#each data}}" + template_body + "{{/each}}</div>"
    )
    return {
        **BASE, "viz_type": "handlebars", "query_mode": "aggregate", "groupby": [], "metrics": metrics,
        "adhoc_filters": [where(f) for f in filters], "row_limit": 10,  # 1 would trip the "row limit reached" warning
        "handlebarsTemplate": html, "styleTemplate": "",
    }


def value_line(value, line, tone="", when=None, empty="none in the period"):
    """Value and denominator line. A rate tile (value `{{pct}}%` over a denominator `d`) shows "None yet" when the
    denominator is 0 instead of a bare "%"; pass `when` to guard on another field."""
    cls = f" crs-kpi-{tone}" if tone else ""
    body = (f'<div class="crs-kpi-value">{value}</div>'
            f'<div class="crs-kpi-sub{cls}">{line}</div>')
    if when is None and value == "{{pct}}%" and "{{formatNumber d}}" in line:
        when = "d"
    if not when:
        return body
    return (f"{{{{#if {when}}}}}{body}{{{{else}}}}<div class=\"crs-kpi-value\">None yet</div>"
            f'<div class="crs-kpi-sub">{empty}</div>{{{{/if}}}}')


LABELS = {"channel": "Channel", "branch_id": "Branch", "lane": "Lane", "model_version": "Model version",
          "reason_code": "Reason", "score_range": "Score range", "measure": "Measure", "stage": "Stage",
          "status": "Status", "alias": "Alias", "feature": "Input", "decision_date": "Date",
          "recommendation": "Model recommendation", "override_direction": "Override", "top_reason_code": "Top reason",
          "final_disposition": "Final decision", "auc": "AUC", "gini": "Gini", "ks": "KS",
          "feature_set_name": "Feature set", "feature_set_sha256": "Feature set hash", "validated_by": "Validated by",
          "validated_at": "Validated", "activated_at": "Activated", "requested_champion": "Requested champion",
          "requested_challenger": "Requested challenger", "parity_gap": "Parity gap",
          "investigate": "Investigate at", "act": "Act at", "agreed_by": "Agreed by", "signed_at": "Signed",
          "public_id": "Application", "kind": "Kind", "model_lean": "Model lean",
          "decided_by_role": "Decided by", "bureau_segment": "Bureau segment", "champion_decision": "Champion",
          "challenger_decision": "Challenger", "swap_class": "Swap class", "policy_version": "Policy version",
          "approve_below": "Approve below", "reject_above": "Reject above", "effective_from": "Effective from",
          "signed_off_by": "Signed off by", "is_signed": "Signed", "anchor": "Anchor", "cutoff": "Cutoff",
          "approve_rate": "Approve rate", "bad_rate_approved": "Bad rate of approved", "refer_rate": "Refer rate", "reason_code_list": "Reasons", "decided_at": "Decided"}


def table(groupby, metrics, sort_metric=None, descending=True, formats=None, hidden=(), cond=(), bars=False,
          raw_columns=None, order_by=None, limit=1000, page=0):
    p = {**BASE, "viz_type": "table", "include_search": False, "page_length": page, "show_cell_bars": bars,
         "table_timestamp_format": "smart_date", "allow_render_html": False, "row_limit": limit,
         "color_pn": False, "align_pn": False, "show_totals": False}
    config = {m: {"d3NumberFormat": f} for m, f in (formats or {}).items()}
    for col in list(groupby or []) + list(raw_columns or []):
        if col in LABELS:
            config[col] = {**config.get(col, {}), "customColumnName": LABELS[col]}
    for h in hidden:
        config[h] = {**config.get(h, {}), "visible": False}
    p["column_config"] = config
    p["conditional_formatting"] = list(cond)
    if raw_columns:
        p.update({"query_mode": "raw", "all_columns": raw_columns, "order_by_cols": [order_by] if order_by else []})
    else:
        p.update({"query_mode": "aggregate", "groupby": groupby, "metrics": metrics, "percent_metrics": [],
                  "order_desc": descending})
        if sort_metric:
            p["timeseries_limit_metric"] = sort_metric
    return p


def fill(column, operator, target, colour):
    return {"column": column, "operator": operator, "targetValue": target, "colorScheme": colour}


def annotation(name, value, colour):
    return {"name": name, "annotationType": "FORMULA", "sourceType": "", "value": value, "show": True,
            "color": colour, "style": "dashed", "width": 1, "opacity": "opacityLow", "showLabel": True,
            "showMarkers": False, "overrides": {}}


def timeseries(kind, x, metrics, groupby=(), stack=False, normalize=False, annotations=(), grain="P1D",
               fmt=",d", orientation="vertical", y_title=""):
    p = {**BASE, "viz_type": "echarts_timeseries_bar" if kind == "bar" else "echarts_timeseries_line",
         "x_axis": x, "time_grain_sqla": grain, "metrics": metrics, "groupby": list(groupby), "granularity_sqla": x,
         "y_axis_format": fmt, "show_legend": bool(groupby) or len(metrics) > 1, "legendType": "plain",
         "legendOrientation": "top", "zoomable": False, "rich_tooltip": True, "tooltipTimeFormat": "smart_date",
         "orientation": orientation, "x_axis_time_format": "smart_date", "y_axis_title": y_title,
         "annotation_layers": list(annotations), "truncate_metric": True, "show_value": False,
         "markerEnabled": False, "forecastEnabled": False, "order_desc": True}
    if stack:
        p["stack"] = "Stack"
    if normalize:
        p["contributionMode"] = "row"
    return p


def bar(x, metrics, orientation="vertical", fmt=",d", sort_metric=None, descending=True, limit=10, show_value=True,
        colour=palette.APPROVED):
    return {**BASE, "viz_type": "echarts_timeseries_bar", "x_axis": x, "metrics": metrics, "groupby": [],
            "orientation": orientation, "y_axis_format": fmt, "show_legend": False, "show_value": show_value,
            "x_axis_sort": metrics[0]["label"] if sort_metric is None else sort_metric["label"],
            "x_axis_sort_asc": not descending, "x_axis_sort_series": "sum", "row_limit": limit, "color_scheme": palette.SCHEME_ID,
            "truncate_metric": True, "rich_tooltip": True, "zoomable": False, "forecastEnabled": False,
            "series_limit": 0, "x_axis_force_categorical": True}
