"""Credit risk and policy: are we approving the applicants the policy intends, and where do people overrule the model?"""

from functools import partial

from ..spec import (Chart, Dashboard, Markdown, NativeFilter, S, fill, kpi, metric, ratio, table, timeseries,
                    value_line)

KEY = "risk_policy"
C = partial(Chart, dashboard=KEY)
ROLES = ("CRS Risk",)


def share_tile(title, dataset, column, tone=""):
    return C(f"kpi_{column}", title, dataset, "handlebars", kpi(
        title, value_line("{{pct}}%", "{{formatNumber n}} of {{formatNumber d}} decided", tone),
        [metric("pct", ratio(S(column), S("decided"))), metric("n", S(column)), metric("d", S("decided"))]), 2, 18)


def override_tile(title, column, note):
    return C(f"kpi_{column}", title, "mart_final_score_daily", "handlebars", kpi(
        title, value_line("{{pct}}%", "{{formatNumber n}} of {{formatNumber d}} reviewed" + note),
        [metric("pct", ratio(S(column), S("manual_review"))), metric("n", S(column)), metric("d", S("manual_review"))]),
        3, 18)


MIX = timeseries(
    "bar", "decision_date",
    [metric("Approved", S("approved")), metric("Manual review", S("manual_review")), metric("Rejected", S("rejected"))],
    stack=True, normalize=True, fmt=".0%")

CARDS = [
    share_tile("Approved", "mart_decision_mix_daily", "approved"),
    share_tile("Rejected", "mart_decision_mix_daily", "rejected"),
    share_tile("Sent to manual review", "mart_decision_mix_daily", "manual_review"),
    override_tile("Low-side overrides", "low_side_overrides", " · proposed limit 5%"),
    override_tile("High-side overrides", "high_side_overrides", ""),
    C("mix", "Decision mix by day", "mart_decision_mix_daily", "echarts_timeseries_bar", MIX, 7, 40),
    C("reasons", "Top reasons for rejection", "mart_reason_codes_daily", "table", table(
        ["reason_code"],
        [metric("Decisions", S("decisions_with_reason")),
         metric("Share of rejections (%)", ratio(S("decisions_with_reason"), S("decisions_in_outcome")))],
        sort_metric=metric("Decisions", S("decisions_with_reason")), limit=8,
        formats={"Decisions": ",d", "Share of rejections (%)": ",.0f"}, bars=True), 5, 40),
    C("final_score", "Final score report", "mart_final_score_daily", "table", table(
        ["score_range", "score_bin_order"],
        [metric("Applicants", S("applicants")), metric("Approved", S("approved")),
         metric("Approved (%)", ratio(S("approved"), S("applicants"))),
         metric("Manual review", S("manual_review")), metric("Low-side override", S("low_side_overrides")),
         metric("High-side override", S("high_side_overrides"))],
        sort_metric=metric("Bin", "MIN(score_bin_order)"), descending=False, hidden=["score_bin_order"],
        formats={"Applicants": ",d", "Approved": ",d", "Manual review": ",d", "Approved (%)": ",.1f",
                 "Low-side override": ",d", "High-side override": ",d"},
        cond=[fill("Manual review", ">", 0, "#FEF3E2")]), 12, 44),
    C("overrides", "Overrides: model recommendation against final decision", "mart_override_matrix_daily", "table",
      table(["recommendation", "override_direction", "top_reason_code"],
            [metric("Final: approved",
                    "SUM(CASE WHEN final_disposition = 'approved' THEN applications ELSE 0 END)"),
             metric("Final: rejected",
                    "SUM(CASE WHEN final_disposition = 'rejected' THEN applications ELSE 0 END)"),
             metric("Applications", S("applications"))],
            sort_metric=metric("Applications", S("applications")),
            formats={"Final: approved": ",d", "Final: rejected": ",d", "Applications": ",d"},
            cond=[fill("override_direction", "==", "low_side", "#FDECEE"),
                  fill("override_direction", "==", "high_side", "#FEF3E2")]), 12, 36),
]

DASHBOARD = Dashboard(
    key=KEY, title="Credit risk and policy", slug="crs-risk-policy", roles=ROLES,
    question="Are we approving the applicants the policy intends, and where do people overrule the model?",
    rows=[
        CARDS[0:5],
        [CARDS[5], CARDS[6]],
        [CARDS[7]],
        [CARDS[8]],
        [Markdown("footnote", '<p class="crs-note">Reason codes come from the model\'s attributions; a rising share of '
                              'one reason is a question for the model owner. Every override needs a named reason code; '
                              '"other" is not accepted. The reason share divides by the outcome total on the days the '
                              'reason appears.</p>', 12, 6)],
    ],
    filters=[
        NativeFilter("period", "Period (UTC)", "time", default="Last week"),
        NativeFilter("model", "Model version", "select", "model_version",
                     ("mart_decision_mix_daily", "mart_final_score_daily", "mart_override_matrix_daily",
                      "mart_reason_codes_daily")),
        NativeFilter("channel", "Channel", "select", "channel", ("mart_decision_mix_daily",)),
    ],
)
