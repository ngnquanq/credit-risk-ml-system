"""Model governance and evidence: which model and policy made each decision, who approved them, is the evidence complete?"""

from functools import partial

from ..spec import LAST_30_DAYS, Chart, Dashboard, Markdown, NativeFilter, fill, kpi, metric, ratio, table, value_line, where

KEY = "governance"
C = partial(Chart, dashboard=KEY)
ROLES = ("CRS Risk", "CRS Model", "CRS Audit")

# Override-log rows (Postgres reporting.override_log): classic overrides plus referral decisions against the lean.
LOGGED = "kind IS NOT NULL"
NAMED = f"{LOGGED} AND reason_code IS NOT NULL AND lower(reason_code) NOT IN ('', 'other')"

CARDS = [
    C("kpi_champion", "Champion model", "model_versions", "handlebars", kpi(
        "Champion model", value_line("{{version}}", "since {{since}}"),
        [metric("version", "maxIf(model_version, alias = 'champion')"),
         metric("since", "formatDateTime(maxIf(promoted_at, alias = 'champion'), '%d %b %Y')")]), 3, 22),
    C("kpi_named", "Decisions against the model with a named reason", "override_log", "handlebars", kpi(
        "Decisions against the model with a named reason",
        value_line("{{pct}}%", "{{formatNumber n}} of {{formatNumber d}} · none marked other"),
        [metric("pct", ratio(f"SUM(CASE WHEN {NAMED} THEN 1 ELSE 0 END)", f"SUM(CASE WHEN {LOGGED} THEN 1 ELSE 0 END)")),
         metric("n", f"SUM(CASE WHEN {NAMED} THEN 1 ELSE 0 END)"),
         metric("d", f"SUM(CASE WHEN {LOGGED} THEN 1 ELSE 0 END)")]), 3, 22),
    C("kpi_signoffs", "Open sign-offs", "sign_offs", "handlebars", kpi(
        "Open sign-offs", value_line("{{open}}", "{{rejected}} rejected / {{approved}} approved"),
        [metric("open", "countIf(status = 'open')"), metric("rejected", "countIf(status = 'rejected')"),
         metric("approved", "countIf(status = 'approved')")]), 2, 22),

    C("kpi_evidence", "Decisions with full evidence", "mart_decision_reporting_daily", "handlebars", kpi(
        "Decisions with full evidence",
        value_line("{{pct}}%", "{{formatNumber n}} of {{formatNumber d}} decision records · evidence available"),
        [metric("pct", ratio("SUM(CASE WHEN evidence_status = 'available' THEN decision_record_count ELSE 0 END)",
                             "SUM(decision_record_count)")),
         metric("n", "SUM(CASE WHEN evidence_status = 'available' THEN decision_record_count ELSE 0 END)"),
         metric("d", "SUM(decision_record_count)")]), 2, 22),

    C("versions", "Model versions", "model_versions", "table", table(
        [], [], raw_columns=["model_version", "alias", "auc", "gini", "ks", "feature_set_name", "feature_set_sha256",
                             "validated_by", "validated_at", "promoted_at", "parity_gap"],
        order_by='["promoted_at", false]',
        formats={"auc": ".3f", "gini": ".3f", "ks": ".3f", "parity_gap": ".1e"}), 12, 28),
    C("thresholds", "Thresholds agreed before go-live", "reporting_thresholds", "table", table(
        [], [], raw_columns=["measure", "investigate", "act", "agreed_by"], order_by='["measure", true]',
        cond=[fill("agreed_by", "==", "proposed", "#FEF3E2")]), 6, 30),
    C("signoffs", "Sign-offs for the champion", "sign_offs", "table", table(
        [], [], raw_columns=["stage", "status", "signed_at"], order_by='["signed_at", true]',
        cond=[fill("status", "==", "open", "#FEF3E2"), fill("status", "==", "rejected", "#FDECEE")]), 6, 30),
    C("override_log", "Decisions against the model", "override_log", "table", table(
        [], [], raw_columns=["decided_at", "public_id", "kind", "recommendation", "final_disposition", "reason_code",
                             "decided_by_role"], order_by='["decided_at", false]', limit=50,
        cond=[fill("kind", "==", "approved_against_lean", "#FDECEE"),
              fill("kind", "==", "rejected_against_lean", "#FEF3E2"),
              fill("kind", "==", "low_side_override", "#FDECEE"),
              fill("kind", "==", "high_side_override", "#FEF3E2")]), 12, 36),
]

POLICY_RATES = {name: ".1%" for name in ("approve_rate", "bad_rate_approved", "refer_rate")}
POLICY_RATES.update({name: ".2f" for name in ("approve_below", "reject_above", "cutoff")})
POLICY_CARDS = [
    C("policy_versions", "Versioned cutoff policy", "policy_versions", "table", table(
        [], [], raw_columns=["policy_version", "approve_below", "reject_above", "effective_from", "signed_off_by",
                             "is_signed"], order_by='["effective_from", false]', formats=POLICY_RATES), 12, 16),
    C("policy_recommendation", "Holdout strategy anchors", "policy_recommendation", "table", table(
        [], [], raw_columns=["model_version", "anchor", "approve_below", "reject_above", "approve_rate",
                             "bad_rate_approved", "refer_rate"], formats=POLICY_RATES), 12, 25),
    C("policy_strategy_curve", "Cutoff trade-offs on the labelled holdout", "policy_strategy_curve", "table", table(
        [], [], raw_columns=["model_version", "cutoff", "approve_rate", "bad_rate_approved", "refer_rate"],
        order_by='["cutoff", true]', formats=POLICY_RATES, page=10), 12, 40),
    C("monthly_overrides", "Overrides by reason and reviewer role", "override_log", "table", {
        **table(["kind", "reason_code", "decided_by_role"], [metric("Overrides", "COUNT(*)")]),
        "adhoc_filters": [where("kind IN ('low_side_override', 'high_side_override')")],
    }, 12, 30),
]

PENDING = Markdown(
    "pending", '<div class="crs-kpi"><div class="crs-kpi-label">Audit hash chain</div>'
               '<div class="crs-kpi-value">Staff portal</div>'
               '<div class="crs-kpi-sub">daily check; result not published to BI</div>'
               '</div></div>', 2, 22)

DASHBOARD = Dashboard(
    key=KEY, title="Model governance and evidence", slug="crs-governance", roles=ROLES,
    question="Which model and policy made each decision, who approved them, and is the evidence complete?",
    rows=[
        [*CARDS[0:4], PENDING], [CARDS[4]], [CARDS[5], CARDS[6]], [CARDS[7]],
        *[[card] for card in POLICY_CARDS],
        [Markdown("footnote", '<p class="crs-note">No applicant names, ID numbers or contact data. Parity gap: largest '
                              'difference between training and serving on the golden set (limit 1e-5). The full trace '
                              'of one application, with the people involved, stays in the staff portal audit view.'
                              '</p>', 12, 6)],
    ],
    filters=[
        NativeFilter("period", "Period (UTC)", "time", default=LAST_30_DAYS),
        NativeFilter("model", "Model version", "select", "model_version",
                     ("model_versions", "sign_offs", "mart_override_matrix_daily",
                      "policy_strategy_curve", "policy_recommendation")),
    ],
)
