"""Model stability: do today's applicants still look like the population the model was built on?"""

from functools import partial

from .. import palette
from ..spec import (Chart, Dashboard, Markdown, NativeFilter, bar, annotation, fill, kpi, metric, table,
                    timeseries, value_line)

KEY = "model_stability"
C = partial(Chart, dashboard=KEY)
ROLES = ("CRS Risk", "CRS Model")

# Mirror services/model-lifecycle/reporting-publish/thresholds.yaml; a unit test compares them with the brief.
PSI_INVESTIGATE, PSI_ACT = 0.10, 0.25
CSI_INVESTIGATE, CSI_ACT = 0.10, 0.25


def latest(table_name):
    return f"report_date = (SELECT max(report_date) FROM model_monitoring.{table_name} FINAL)"


def state(expr, investigate, act):
    return f"multiIf({expr} >= {act}, 'alert', {expr} >= {investigate}, 'investigate', 'stable')"


SUMMARY_LATEST = ["report_date = (SELECT max(report_date) FROM model_monitoring.model_monitoring_summary_daily FINAL)"]
PSI = "argMax(score_psi, report_date)"
SHADOW = "argMax(shadow_version, report_date)"

CARDS = [
    C("kpi_psi", "Score PSI", "model_monitoring_summary_daily", "handlebars", kpi(
        "Score PSI",
        value_line("{{psi}}", '<span class="crs-chip crs-chip-{{state}}">{{state}}</span> '
                              "0.10 investigate · 0.25 act"),
        [metric("psi", f"ROUND({PSI}, 3)"), metric("state", state(PSI, PSI_INVESTIGATE, PSI_ACT))]), 3, 18),
    C("kpi_inputs", "Inputs to investigate", "model_feature_stability_daily", "handlebars", kpi(
        "Inputs to investigate",
        value_line("{{n}}", "of {{total}} · CSI 0.10 or more", "investigate"),
        [metric("n", f"uniqExactIf(feature, csi >= {CSI_INVESTIGATE})"), metric("total", "uniqExact(feature)")],
        [latest("model_feature_stability_daily")]), 3, 18),
    C("kpi_missing", "Input missing rate", "model_feature_stability_daily", "handlebars", kpi(
        "Input missing rate", value_line("{{live}}%", "development {{dev}}%"),
        [metric("live", "ROUND(100 * avg(missing_rate), 1)"), metric("dev", "ROUND(100 * avg(dev_missing_rate), 1)")],
        [latest("model_feature_stability_daily")]), 3, 18),
    C("kpi_shadow", "Challenger in shadow", "model_monitoring_summary_daily", "handlebars", kpi(
        "Challenger in shadow",
        value_line("{{version}}", "{{#if shadow_psi}}shadow PSI {{shadow_psi}} · band agreement {{agreement}}%"
                                  "{{else}}shadow PSI and band agreement appear when one runs{{/if}}"),
        [metric("version", f"multiIf({SHADOW} IS NULL OR {SHADOW} = '', 'None', {SHADOW})"),
         metric("shadow_psi", "ROUND(argMax(shadow_psi, report_date), 3)"),
         metric("agreement", "ROUND(100 * argMax(band_agreement, report_date), 1)")], SUMMARY_LATEST), 3, 18),

    C("sst", "System stability report", "model_stability_bins_daily", "table", table(
        ["score_range", "bin_order"],
        # expected_pct and actual_pct are published as percent (0..100); divide to show them as fractions with .1%
        [metric("Expected", "AVG(expected_pct) / 100"), metric("Actual", "AVG(actual_pct) / 100"),
         metric("A - E", "(AVG(actual_pct) - AVG(expected_pct)) / 100"), metric("Index", "SUM(index_value)")],
        sort_metric=metric("Bin", "MIN(bin_order)"), descending=False, hidden=["bin_order"], bars=True,
        formats={"Expected": ".1%", "Actual": ".1%", "A - E": "+.1%", "Index": ".4f"}) | {"show_totals": True,
        "adhoc_filters": [{"expressionType": "SQL", "clause": "WHERE", "sqlExpression": latest("model_stability_bins_daily")}]},
      6, 50),
    C("psi_trend", "Score PSI over time", "model_monitoring_summary_daily", "echarts_timeseries_line",
      timeseries("line", "report_date", [metric("Score PSI", "AVG(score_psi)")], fmt=".3f", annotations=[
          annotation("Investigate 0.10", str(PSI_INVESTIGATE), palette.INVESTIGATE),
          annotation("Act 0.25", str(PSI_ACT), palette.REJECTED)]), 6, 50),
    C("csi", "Inputs by characteristic stability (CSI)", "model_feature_stability_daily", "table", table(
        ["feature"],
        [metric("CSI", "AVG(csi)"),
         metric("Status", state("AVG(csi)", CSI_INVESTIGATE, CSI_ACT).replace("'alert'", "'Act'")
                .replace("'investigate'", "'Investigate'").replace("'stable'", "'Stable'"))],
        sort_metric=metric("CSI", "AVG(csi)"), limit=8, formats={"CSI": ".3f"},
        cond=[fill("CSI", ">=", CSI_ACT, "#FDECEE"), fill("CSI", ">=", CSI_INVESTIGATE, "#FEF3E2"),
              fill("Status", "==", "Act", "#FDECEE"), fill("Status", "==", "Investigate", "#FEF3E2")]) | {
        "adhoc_filters": [{"expressionType": "SQL", "clause": "WHERE",
                           "sqlExpression": latest("model_feature_stability_daily")}]}, 6, 40),
    C("dev_bad_rate", "Development baseline: bad rate by score decile", "model_dev_gains", "echarts_timeseries_bar",
      bar("decile", [metric("Bad rate", "AVG(bad_rate)")], fmt=".1%", sort_metric={"label": "decile"},
          descending=False), 3, 40),
    C("dev_summary", "Development holdout metrics", "model_dev_summary", "handlebars", kpi(
        "Development holdout",
        value_line("AUC {{auc}}", "Gini {{gini}} · KS {{ks}} · {{formatNumber n}} applications"),
        [metric("auc", "ROUND(AVG(auc), 3)"), metric("gini", "ROUND(AVG(gini), 3)"), metric("ks", "ROUND(AVG(ks), 3)"),
         metric("n", "MAX(applications)")]), 3, 40),
]

DASHBOARD = Dashboard(
    key=KEY, title="Model stability", slug="crs-model-stability", roles=ROLES,
    question="Do today's applicants still look like the population the model was built on?",
    rows=[
        CARDS[0:4], [CARDS[4], CARDS[5]], [CARDS[6], CARDS[7], CARDS[8]],
        [Markdown("footnote", '<p class="crs-note">Development population: the Kaggle holdout, not live loans. Live '
                              'bad rates, vintages and realised Gini need repayment outcomes, which this platform does '
                              'not have yet. Thresholds: PSI 0.10 investigate, 0.25 significant. When a characteristic '
                              'moves, check the source system before blaming the applicants.</p>', 12, 7)],
    ],
    filters=[
        NativeFilter("period", "Compare (UTC)", "time", default="Last month"),
        NativeFilter("model", "Model version", "select", "model_version",
                     ("model_monitoring_summary_daily", "model_stability_bins_daily", "model_feature_stability_daily",
                      "model_dev_gains", "model_dev_summary")),
    ],
)
