"""Credit operations: is the decision flow keeping up today? Near real time, from the operations database."""

from functools import partial

from ..spec import (LAST_7_DAYS, Chart, Dashboard, Markdown, NativeFilter, S, fill, kpi, metric, ratio, table,
                    timeseries, value_line)

KEY = "operations"
C = partial(Chart, dashboard=KEY)
ROLES = ("CRS Ops", "CRS Risk")

BUCKETS = (("under_2h", "Under 2 h"), ("2h_8h", "2 to 8 h"), ("8h_24h", "8 to 24 h"), ("over_24h", "Over 24 h"))
# Reason codes as the scoring engine and decision recorder write them (services/scoring/policy.py, engine.py).
REASONS = ((("score_band",), "score in review band"),
           (("features_incomplete", "feature_data_unavailable"), "features incomplete"),
           (("scoring_unavailable", "model_unavailable"), "scoring unavailable"),
           (("thin_file",), "no credit history at the bureau"),
           (("dead_letter",), "dead letter"))


def _bucket(name):
    return f"COALESCE(SUM(CASE WHEN age_bucket = '{name}' THEN applications ELSE 0 END), 0)"


def _reason(names):
    codes = ", ".join(f"'{n}'" for n in names)
    return f"COALESCE(SUM(CASE WHEN reason IN ({codes}) THEN applications ELSE 0 END), 0)"


def _queue_template():
    rows = "".join(
        f'<div class="crs-bar-row"><span>{label}</span>'
        f'<progress max="{{{{total}}}}" value="{{{{b{i}}}}}"></progress><span>{{{{formatNumber b{i}}}}}</span></div>'
        for i, (_, label) in enumerate(BUCKETS))
    why = " · ".join(f"{label} {{{{formatNumber r{i}}}}}" for i, (_, label) in enumerate(REASONS))
    return (f'<div class="crs-queue">{rows}<p class="crs-note">Why they wait: {why} · other '
            f'{{{{formatNumber r_other}}}}.</p></div>')


queue_metrics = (
    [metric("total", "COALESCE(SUM(applications), 0)")]
    + [metric(f"b{i}", _bucket(n)) for i, (n, _) in enumerate(BUCKETS)]
    + [metric(f"r{i}", _reason(n)) for i, (n, _) in enumerate(REASONS)]
    + [metric("r_other", "COALESCE(SUM(applications), 0) - " + " - ".join(_reason(n) for n, _ in REASONS))]
)
queue_params = kpi("Review queue by waiting time", _queue_template(), queue_metrics)
queue_params["handlebarsTemplate"] = queue_params["handlebarsTemplate"].replace(
    '<div class="crs-kpi"><div class="crs-kpi-label">Review queue by waiting time</div>',
    '<div class="crs-card-body"><h2 class="crs-card-title">Review queue by waiting time</h2>')

CARDS = [
    C("kpi_applications", "Applications", "submission_daily", "handlebars", kpi(
        "Applications", value_line("{{formatNumber value}}", "submitted in the period, UTC days"),
        [metric("value", S("submissions"))]), 2, 22),
    C("kpi_automated", "Decided automatically", "decision_outcomes_daily", "handlebars", kpi(
        "Decided automatically", value_line("{{pct}}%", "{{formatNumber n}} of {{formatNumber d}} decided"),
        [metric("pct", ratio(S("automated"), S("decided"))), metric("n", S("automated")), metric("d", S("decided"))]),
        2, 22),
    C("kpi_waiting", "Waiting for review", "review_queue_now", "handlebars", kpi(
        "Waiting for review",
        value_line("{{formatNumber value}}", "oldest {{oldest}} h · {{over}} over 24 h", "alert"),
        [metric("value", "COALESCE(SUM(applications), 0)"),
         metric("oldest", "COALESCE(ROUND(MAX(oldest_wait_seconds) / 3600.0, 0), 0)"),
         metric("over", _bucket("over_24h"))]), 2, 22),
    C("kpi_auto_p90", "Automated decision, p90 (daily average)", "time_to_decision_daily", "handlebars", kpi(
        "Automated decision, p90 (daily average)",
        "{{#if n}}" + value_line("{{p90}} s", "p50 {{p50}} s · {{over}}% over the {{target}} s target")
        + "{{else}}" + value_line("None yet", "no automated decisions in the period") + "{{/if}}",
        [metric("p90", "ROUND(SUM(p90_seconds * decided) / nullIf(SUM(decided), 0), 1)"),
         metric("p50", "ROUND(SUM(p50_seconds * decided) / nullIf(SUM(decided), 0), 1)"),
         metric("over", ratio(S("over_target"), S("decided"))), metric("n", "COALESCE(SUM(decided), 0)"),
         metric("target", "MAX(target_seconds)")], ["lane = 'automated'"]), 2, 22),
    C("kpi_manual_p50", "Manual decision, p50 (daily average)", "time_to_decision_daily", "handlebars", kpi(
        "Manual decision, p50 (daily average)",
        "{{#if n}}" + value_line("{{h}} h {{m}} m", "{{formatNumber n}} reviewed · {{over}}% over the {{target}} h target")
        + "{{else}}" + value_line("None yet", "no manual decisions in the period") + "{{/if}}",
        [metric("h", "FLOOR(SUM(p50_seconds * decided) / nullIf(SUM(decided), 0) / 3600)"),
         metric("m", "FLOOR(MOD(FLOOR(SUM(p50_seconds * decided) / nullIf(SUM(decided), 0)), 3600) / 60)"),
         metric("n", "COALESCE(SUM(decided), 0)"), metric("over", ratio(S("over_target"), S("decided"))),
         metric("target", "MAX(target_seconds) / 3600")],
        ["lane = 'manual'"]), 2, 22),
    C("kpi_unavailable", "Scoring unavailable", "decision_outcomes_daily", "handlebars", kpi(
        "Scoring unavailable",
        value_line("{{pct}}%", "{{formatNumber n}} of {{formatNumber d}} · sent to review"),
        [metric("pct", ratio(S("scoring_unavailable"), S("decided"), 2)), metric("n", S("scoring_unavailable")),
         metric("d", S("decided"))]), 2, 22),

    C("per_hour", "Applications per hour", "submission_hourly", "echarts_timeseries_bar",
      timeseries("bar", "submission_hour", [metric("Applications", S("submissions"))], grain="PT1H"), 6, 38),
    C("queue", "Review queue by waiting time", "review_queue_now", "handlebars", queue_params, 6, 38),
    C("time_to_decision", "Time to decision", "time_to_decision_daily", "table", table(
        ["lane"],
        [metric("Decided", S("decided")),
         metric("p50 (s)", "ROUND(SUM(p50_seconds * decided) / nullIf(SUM(decided), 0), 1)"),
         metric("p90 (s)", "ROUND(SUM(p90_seconds * decided) / nullIf(SUM(decided), 0), 1)"),
         metric("p99 (s)", "ROUND(SUM(p99_seconds * decided) / nullIf(SUM(decided), 0), 1)"),
         metric("Over target", S("over_target")),
         metric("Over target (%)", ratio(S("over_target"), S("decided")))],
        sort_metric=metric("Decided", S("decided")),
        formats={"Decided": ",d", "Over target": ",d", "p50 (s)": ",.1f", "p90 (s)": ",.1f", "p99 (s)": ",.1f",
                 "Over target (%)": ",.1f"},
        cond=[fill("Over target (%)", ">", 0, "#FDECEE")]), 6, 30),
    C("by_channel", "By channel and branch", "decision_outcomes_daily", "table", table(
        ["channel", "branch_id"],
        [metric("Applications", S("decided")), metric("Automated (%)", ratio(S("automated"), S("decided"))),
         metric("To review", S("manual_review")),
         metric("To review (%)", ratio(S("manual_review"), S("decided"))),
         metric("Unavailable", S("scoring_unavailable"))],
        sort_metric=metric("Applications", S("decided")),
        formats={"Applications": ",d", "To review": ",d", "Unavailable": ",d", "Automated (%)": ",.1f",
                 "To review (%)": ",.1f"}), 6, 30),
]

DASHBOARD = Dashboard(
    key=KEY, title="Credit operations", slug="crs-credit-operations", roles=ROLES,
    question="Is the decision flow keeping up today? Near real time, from the operations database.",
    rows=[
        [*CARDS[0:6]],
        [CARDS[6], CARDS[7]],
        [CARDS[8], CARDS[9]],
        [Markdown("footnote", '<p class="crs-note">Counts only. No applicant names or IDs on any dashboard. '
                              'Time to decision runs from submission to the decision row; targets: automated under '
                              '10 s, manual under 8 h. The percentile tiles are decided-weighted averages of daily percentiles, not the percentile of '
                              'all decisions in the period.</p>', 12, 9)],
    ],
    filters=[
        NativeFilter("period", "Period (UTC)", "time", default=LAST_7_DAYS),
        NativeFilter("channel", "Channel", "select", "channel",
                     ("decision_outcomes_daily", "submission_daily", "submission_hourly")),
        NativeFilter("branch", "Branch", "select", "branch_id",
                     ("decision_outcomes_daily", "submission_daily", "submission_hourly")),
    ],
)
