"""Model stability: do today's applicants still look like the population the model was built on?"""

from functools import partial

from .. import palette
from ..spec import (LAST_30_DAYS, Chart, Dashboard, Markdown, NativeFilter, S, bar, annotation, fill, kpi, metric, table,
                    timeseries, value_line)

KEY = "model_stability"
C = partial(Chart, dashboard=KEY)
ROLES = ("CRS Risk", "CRS Model")

# Mirror services/model-lifecycle/reporting-publish/thresholds.yaml; a unit test compares them with the brief.
PSI_INVESTIGATE, PSI_ACT = 0.10, 0.25
CSI_INVESTIGATE, CSI_ACT = 0.10, 0.25


def state(expr, investigate, act):
    return f"multiIf({expr} >= {act}, 'alert', {expr} >= {investigate}, 'investigate', 'stable')"


PSI = "argMax(score_psi, report_date)"
SHADOW = "argMax(shadow_version, report_date)"

CARDS = [
    C("kpi_psi", "Score PSI", "model_monitoring_summary_daily", "handlebars", kpi(
        "Score PSI",
        value_line("{{psi}}", '<span class="crs-chip crs-chip-{{state}}">{{state}}</span> '
                              "0.10 investigate · 0.25 act"),
        [metric("psi", f"ROUND({PSI}, 3)"), metric("state", state(PSI, PSI_INVESTIGATE, PSI_ACT))]), 3, 22),
    C("kpi_inputs", "Inputs to investigate", "model_feature_stability_daily", "handlebars", kpi(
        "Inputs to investigate",
        value_line("{{n}}", "of {{total}} · CSI 0.10 or more", "investigate"),
        [metric("n", f"uniqExactIf(feature, csi >= {CSI_INVESTIGATE})"), metric("total", "uniqExact(feature)")]), 3, 22),
    # ADR-0024: PSI and CSI above use only eligible decisions (thick file or full coverage); this tile shows how many
    # that is and how complete the inputs were, so a stable PSI on a small eligible share is not read as "all is well".
    C("kpi_coverage", "Feature coverage at decision time", "model_monitoring_summary_daily", "handlebars", kpi(
        "Feature coverage at decision time",
        "{{#if cov}}" + value_line("{{cov}}%", "eligible for PSI {{eligible}}% · thick file {{thick}}% · "
                                   "no bureau hit {{nohit}}%") + "{{else}}"
        + value_line("None yet", "appears once decisions record coverage") + "{{/if}}",
        [metric("cov", "ROUND(100 * argMax(mean_feature_coverage, report_date), 1)"),
         metric("eligible", "ROUND(100 * argMax(eligible_share, report_date), 1)"),
         metric("thick", "ROUND(100 * argMax(segment_thick_share, report_date), 1)"),
         metric("nohit", "ROUND(100 * argMax(segment_no_hit_share, report_date), 1)")]), 3, 22),
    C("kpi_shadow", "Challenger in shadow", "model_monitoring_summary_daily", "handlebars", kpi(
        "Challenger in shadow",
        value_line("{{version}}", "{{#if shadow_psi}}shadow PSI {{shadow_psi}} · band agreement {{agreement}}%"
                                  "{{else}}shadow PSI and band agreement appear when one runs{{/if}}"),
        [metric("version", f"multiIf({SHADOW} IS NULL OR {SHADOW} = '', 'None', {SHADOW})"),
         metric("shadow_psi", "ROUND(argMax(shadow_psi, report_date), 3)"),
         metric("agreement", "ROUND(100 * argMax(band_agreement, report_date), 1)")]), 3, 22),

    C("sst", "System stability report", "model_stability_bins_daily", "table", table(
        ["score_range", "bin_order"],
        # expected_pct and actual_pct are published as percent (0..100); divide to show them as fractions with .1%
        [metric("Expected", "AVG(expected_pct) / 100"), metric("Actual", "AVG(actual_pct) / 100"),
         metric("A - E", "(AVG(actual_pct) - AVG(expected_pct)) / 100"), metric("Index", "SUM(index_value)")],
        sort_metric=metric("Bin", "MIN(bin_order)"), descending=False, hidden=["bin_order"], bars=True,
        formats={"Expected": ".1%", "Actual": ".1%", "A - E": "+.1%", "Index": ".4f"}) | {"show_totals": True},
      6, 58),
    C("psi_trend", "Score PSI over time", "model_monitoring_summary_daily", "echarts_timeseries_line",
      timeseries("line", "report_date", [metric("Score PSI", "AVG(score_psi)")], fmt=".3f", annotations=[
          annotation("Investigate 0.10", str(PSI_INVESTIGATE), palette.INVESTIGATE),
          annotation("Act 0.25", str(PSI_ACT), palette.REJECTED)]) | {"markerEnabled": True, "markerSize": 8},
      6, 58),
    C("csi", "Inputs by characteristic stability (CSI)", "model_feature_stability_daily", "table", table(
        ["feature"],
        [metric("CSI", "AVG(csi)"),
         metric("Status", state("AVG(csi)", CSI_INVESTIGATE, CSI_ACT).replace("'alert'", "'Act'")
                .replace("'investigate'", "'Investigate'").replace("'stable'", "'Stable'"))],
        sort_metric=metric("CSI", "AVG(csi)"), limit=8, formats={"CSI": ".3f"},
        cond=[fill("CSI", ">=", CSI_ACT, "#FDECEE"), fill("CSI", ">=", CSI_INVESTIGATE, "#FEF3E2"),
              fill("Status", "==", "Act", "#FDECEE"), fill("Status", "==", "Investigate", "#FEF3E2")]), 6, 40),
    C("dev_bad_rate", "Development baseline: bad rate by score decile", "model_dev_gains", "echarts_timeseries_bar",
      bar("decile", [metric("Bad rate", "AVG(bad_rate)")], fmt=".1%", sort_metric={"label": "decile"},
          descending=False, show_value=False), 3, 40),
    C("dev_summary", "Development holdout metrics", "model_dev_summary", "handlebars", kpi(
        "Development holdout",
        value_line("AUC {{auc}}", "Gini {{gini}} · KS {{ks}} · {{formatNumber n}} applications"),
        [metric("auc", "ROUND(AVG(auc), 3)"), metric("gini", "ROUND(AVG(gini), 3)"), metric("ks", "ROUND(AVG(ks), 3)"),
         metric("n", "MAX(applications)")]), 3, 40),

    # Champion against challenger on the same applications. Shadow only: the champion decided every case, so swap-in
    # outcomes are never observed; this compares decisions and rank order, not performance (Siddiqi ch. 10, 12).
    C("swap_set", "Champion against challenger: swap set (shadow)", "mart_challenger_swap_daily", "table", table(
        ["champion_decision", "challenger_decision", "swap_class"],
        [metric("Applications", S("applications")),
         metric("Share (%)", "ROUND(100.0 * SUM(applications) / nullIf(SUM(SUM(applications)) OVER (), 0), 1)")],
        sort_metric=metric("Applications", S("applications")),
        formats={"Applications": ",d", "Share (%)": ",.1f"},
        cond=[fill("swap_class", "==", "swap_in", "#FDECEE"), fill("swap_class", "==", "swap_out", "#FEF3E2")]), 7, 34),
    C("agreement", "Challenger agreement", "mart_challenger_agreement_daily", "handlebars", kpi(
        "Challenger agreement",
        "{{#if pairs}}" + value_line("{{same}}%", "same decision on {{formatNumber pairs}} shared applications · "
                                     "rank correlation {{rho}} · mean score gap {{gap}}")
        + "{{else}}" + value_line("None yet", "appears once a challenger scores in shadow") + "{{/if}}",
        [metric("same", "ROUND(100.0 * SUM(same_decision) / nullIf(SUM(pairs), 0), 1)"),
         metric("pairs", "SUM(pairs)"),
         metric("rho", "ROUND(SUM(rank_correlation * pairs) / nullIf(SUM(pairs), 0), 3)"),
         metric("gap", "ROUND(SUM(mean_abs_score_gap * pairs) / nullIf(SUM(pairs), 0), 3)")]), 5, 34),
    # Shadow policy mix is counterfactual and only describes applications scored by both models.
    C("shadow_impact", "Shadow policy impact (counterfactual)", "mart_challenger_impact_daily", "table", table(
        ["challenger_version"],
        [metric("Paired applications", "SUM(paired_applications)"),
         metric("Challenger approvals (%)", "ROUND(100.0 * SUM(challenger_approvals) / nullIf(SUM(paired_applications), 0), 1)"),
         metric("Challenger rejections (%)", "ROUND(100.0 * SUM(challenger_rejections) / nullIf(SUM(paired_applications), 0), 1)"),
         metric("Champion approvals (%)", "ROUND(100.0 * SUM(champion_approvals) / nullIf(SUM(paired_applications), 0), 1)"),
         metric("Eligible champion applications", "SUM(eligible_champion_applications)"),
         metric("Paired coverage (%)", "ROUND(100.0 * SUM(paired_applications) / nullIf(SUM(eligible_champion_applications), 0), 1)")],
        sort_metric=metric("Paired applications", "SUM(paired_applications)"),
        formats={"Paired applications": ",d", "Challenger approvals (%)": ",.1f",
                 "Challenger rejections (%)": ",.1f", "Champion approvals (%)": ",.1f",
                 "Eligible champion applications": ",d",
                 "Paired coverage (%)": ",.1f"}), 7, 34),
]

DASHBOARD = Dashboard(
    key=KEY, title="Model stability", slug="crs-model-stability", roles=ROLES,
    question="Do today's applicants still look like the population the model was built on?",
    rows=[
        CARDS[0:4], [CARDS[4], CARDS[5]], [CARDS[6], CARDS[7], CARDS[8]], [CARDS[9], CARDS[10]], [CARDS[11]],
        [Markdown("footnote", '<p class="crs-note">Development population: the Kaggle holdout, not live loans. Live '
                              'bad rates, vintages and realised Gini need repayment outcomes, which this platform does '
                              'not have yet. Thresholds: PSI 0.10 investigate, 0.25 significant. When a characteristic '
                              'moves, check the source system before blaming the applicants. The challenger runs in shadow: the '
                              'champion decided every case, so the swap set compares decisions and rank order, '
                              'not performance. The shadow policy mix is counterfactual and limited to paired scored '
                              'applications; paired coverage is shown with it. It does not estimate realized credit '
                              'losses, and outcomes of swap-ins are never observed.</p>', 12, 9)],
    ],
    filters=[
        NativeFilter("period", "Compare (UTC)", "time", default=LAST_30_DAYS),
        NativeFilter("model", "Model version", "select", "model_version",
                     ("model_monitoring_summary_daily", "model_stability_bins_daily", "model_feature_stability_daily",
                      "model_dev_gains", "model_dev_summary", "mart_challenger_swap_daily",
                      "mart_challenger_agreement_daily")),
    ],
)
