"""Credit risk and policy: are we approving the applicants the policy intends, and where do people decide against the model?"""

from functools import partial

from ..spec import (LAST_7_DAYS, Chart, Dashboard, Markdown, NativeFilter, S, fill, kpi, metric, ratio, table, timeseries,
                    value_line, where)

KEY = "risk_policy"
C = partial(Chart, dashboard=KEY)
ROLES = ("CRS Risk",)


def share_tile(title, dataset, column, tone=""):
    return C(f"kpi_{column}", title, dataset, "handlebars", kpi(
        title, value_line("{{pct}}%", "{{formatNumber n}} of {{formatNumber d}} decided", tone),
        [metric("pct", ratio(S(column), S("decided"))), metric("n", S(column)), metric("d", S("decided"))]), 2, 22)


AGAINST = ("(model_lean = 'approve' AND final_disposition = 'rejected') "
           "OR (model_lean = 'reject' AND final_disposition = 'approved')")


def _sum_if(cond):
    return f"SUM(CASE WHEN {cond} THEN applications ELSE 0 END)"


def lean_tile(key, title, lean, final, note):
    """Share of referrals with this lean that the underwriter decided the other way."""
    n, d = _sum_if(f"model_lean = '{lean}' AND final_disposition = '{final}'"), _sum_if(f"model_lean = '{lean}'")
    return C(key, title, "mart_review_outcomes_daily", "handlebars", kpi(
        title, value_line("{{pct}}%", "{{formatNumber n}} of {{formatNumber d}} referrals" + note),
        [metric("pct", ratio(n, d)), metric("n", n), metric("d", d)]), 3, 22)


MIX = timeseries(
    "bar", "decision_date",
    [metric("Approved", S("approved")), metric("Manual review", S("manual_review")), metric("Rejected", S("rejected"))],
    stack=True, normalize=True, fmt=".0%")

CARDS = [
    share_tile("Approved", "mart_decision_mix_daily", "approved"),
    share_tile("Rejected", "mart_decision_mix_daily", "rejected"),
    share_tile("Sent to manual review", "mart_decision_mix_daily", "manual_review"),
    lean_tile("kpi_against_reject", "Approved against a reject lean", "reject", "approved",
              " with a reject lean · proposed limit 5%"),
    lean_tile("kpi_against_approve", "Rejected against an approve lean", "approve", "rejected",
              " with an approve lean"),
    C("mix", "Decision mix by day", "mart_decision_mix_daily", "echarts_timeseries_bar", MIX, 7, 40),
    C("reasons", "Top reasons for rejection", "mart_reason_codes_daily", "table", table(
        ["reason_code"],
        [metric("Decisions", S("decisions_with_reason")),
         metric("Share of rejections (%)", ratio(S("decisions_with_reason"), S("decisions_in_outcome")))],
        sort_metric=metric("Decisions", S("decisions_with_reason")), limit=8,
        formats={"Decisions": ",d", "Share of rejections (%)": ",.0f"}, bars=True)
      | {"adhoc_filters": [where("outcome = 'rejected'")]}, 5, 40),
    # ADR-0024: decisions by what the bureau returned. Thin-file and no-hit applicants go to review by rule, so the
    # model's approve and reject shares are read on the thick-file row.
    C("by_segment", "Decisions by bureau segment", "mart_decision_mix_daily", "table", table(
        ["bureau_segment"],
        [metric("Decided", S("decided")),
         metric("Approved (%)", ratio(S("approved"), S("decided"))),
         metric("To review (%)", ratio(S("manual_review"), S("decided"))),
         metric("Rejected (%)", ratio(S("rejected"), S("decided"))),
         metric("Mean coverage (%)", ratio(S("coverage_sum"), S("with_coverage")))],
        sort_metric=metric("Decided", S("decided")),
        formats={"Decided": ",d", "Approved (%)": ",.1f", "To review (%)": ",.1f", "Rejected (%)": ",.1f",
                 "Mean coverage (%)": ",.1f"}), 12, 26),
    C("final_score", "Final score report", "mart_final_score_daily", "table", table(
        ["score_range", "score_bin_order"],
        [metric("Applicants", S("applicants")), metric("Approved", S("approved")),
         metric("Approved (%)", ratio(S("approved"), S("applicants"))),
         metric("Manual review", S("manual_review"))],
        sort_metric=metric("Bin", "MIN(score_bin_order)"), descending=False, hidden=["score_bin_order"],
        formats={"Applicants": ",d", "Approved": ",d", "Manual review": ",d", "Approved (%)": ",.1f"},
        cond=[fill("Manual review", ">", 0, "#FEF3E2")]), 12, 52),
    C("review_outcomes", "Referral decisions against the model's lean", "mart_review_outcomes_daily", "table",
      table(["model_lean"],
            [metric("Final: approved", _sum_if("final_disposition = 'approved'")),
             metric("Final: rejected", _sum_if("final_disposition = 'rejected'")),
             metric("Referrals decided", S("applications")),
             metric("Against the lean (%)", ratio(_sum_if(AGAINST), _sum_if("model_lean IN ('approve', 'reject')")))],
            sort_metric=metric("Referrals decided", S("applications")),
            formats={"Final: approved": ",d", "Final: rejected": ",d", "Referrals decided": ",d",
                     "Against the lean (%)": ",.1f"},
            cond=[fill("Against the lean (%)", ">=", 5, "#FDECEE")]), 6, 30),
    C("review_reasons", "Reasons given against the lean", "mart_review_outcomes_daily", "table",
      table(["top_reason_code"], [metric("Referrals", _sum_if(AGAINST))],
            sort_metric=metric("Referrals", _sum_if(AGAINST)), limit=8, formats={"Referrals": ",d"}, bars=True,
            ), 6, 30),
]

DASHBOARD = Dashboard(
    key=KEY, title="Credit risk and policy", slug="crs-risk-policy", roles=ROLES,
    question="Are we approving the applicants the policy intends, and where do underwriters decide against the model's lean?",
    rows=[
        CARDS[0:5],
        [CARDS[5], CARDS[6]],
        [CARDS[7]],
        [CARDS[8]],
        [CARDS[9], CARDS[10]],
        [Markdown("footnote", '<p class="crs-note">Referrals are decided by underwriters; this page shows how often '
                              'they go against the model\'s lean (score below or above the middle of the review band). '
                              'Senior underwriters may also override an automated approve or reject within the low-side '
                              'floor (ADR-0025); those appear on the governance page. Every human decision needs a named '
                              'reason code; "other" is not accepted. The reason share divides by the rejections on the '
                              'days the reason appears.</p>', 12, 8)],
    ],
    filters=[
        NativeFilter("period", "Period (UTC)", "time", default=LAST_7_DAYS),
        NativeFilter("model", "Model version", "select", "model_version",
                     ("mart_decision_mix_daily", "mart_final_score_daily", "mart_review_outcomes_daily",
                      "mart_reason_codes_daily")),
        NativeFilter("segment", "Bureau segment", "select", "bureau_segment", ("mart_decision_mix_daily",)),
        NativeFilter("channel", "Channel", "select", "channel",
                     ("mart_decision_mix_daily", "mart_review_outcomes_daily")),
    ],
)
