from ..spec import BASE, Chart, metric, where
from . import governance, model_stability, operations, risk_policy

ALL = (operations.DASHBOARD, risk_policy.DASHBOARD, model_stability.DASHBOARD, governance.DASHBOARD)


def _strip(dash, dataset, expr, filters, source):
    """Freshness strip: when the data was last refreshed, where from, and the denominator rule."""
    html = ('<div class="crs-strip"><strong>{{#each data}}Data as of {{as_of}}{{/each}}</strong>'
            f"<span>Source: {source}</span><span>Every rate shows its count and denominator</span></div>")
    params = {**BASE, "viz_type": "handlebars", "query_mode": "aggregate", "groupby": [], "row_limit": 10,
              "metrics": [metric("as_of", expr)], "adhoc_filters": [where(f) for f in filters],
              "handlebarsTemplate": html, "styleTemplate": ""}
    return Chart("freshness", "Data freshness", dataset, "handlebars", params, 12, 7, dash.key)


_STRIPS = {
    "operations": ("freshness", "to_char(MAX(as_of) AT TIME ZONE 'UTC', 'DD Mon YYYY, HH24:MI') || ' UTC'",
                   ["source = 'automated_decisions'"], "operations database, reporting views"),
    "risk_policy": ("mart_decision_mix_daily", "formatDateTime(MAX(decision_date), '%d %b %Y') || ' (latest day)'",
                    [], "ClickHouse decision marts"),
    "model_stability": ("model_monitoring_summary_daily",
                        "formatDateTime(MAX(report_date), '%d %b %Y') || ' (monitoring report)'", [],
                        "model monitoring reports; thresholds PSI 0.10 investigate, 0.25 significant"),
    "governance": ("mart_override_matrix_daily", "formatDateTime(MAX(decision_date), '%d %b %Y') || ' (latest day)'",
                   [], "model registry, decision marts"),
}
for _d in ALL:
    _ds, _expr, _f, _src = _STRIPS[_d.key]
    _d.rows.insert(0, [_strip(_d, _ds, _expr, _f, _src)])
