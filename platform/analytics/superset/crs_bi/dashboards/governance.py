"""Model governance and evidence: which model and policy made each decision, who approved them, is the evidence complete?"""

from functools import partial

from ..spec import Chart, Dashboard, Markdown, NativeFilter, fill, kpi, metric, ratio, table, value_line

KEY = "governance"
C = partial(Chart, dashboard=KEY)
ROLES = ("CRS Risk", "CRS Model", "CRS Audit")

CHAMPION = "model_version IN (SELECT model_version FROM model_monitoring.model_versions FINAL WHERE alias = 'champion')"
OVERRIDE = "override_direction != 'none'"
NAMED = f"{OVERRIDE} AND top_reason_code IS NOT NULL AND lower(top_reason_code) NOT IN ('', 'other')"

CARDS = [
    C("kpi_champion", "Champion model", "model_versions", "handlebars", kpi(
        "Champion model", value_line("{{version}}", "since {{since}}"),
        [metric("version", "maxIf(model_version, alias = 'champion')"),
         metric("since", "formatDateTime(maxIf(promoted_at, alias = 'champion'), '%d %b %Y')")]), 3, 18),
    C("kpi_named", "Overrides with a named reason", "mart_override_matrix_daily", "handlebars", kpi(
        "Overrides with a named reason",
        value_line("{{pct}}%", "{{formatNumber n}} of {{formatNumber d}} · none marked other"),
        [metric("pct", ratio(f"SUM(CASE WHEN {NAMED} THEN applications ELSE 0 END)",
                             f"SUM(CASE WHEN {OVERRIDE} THEN applications ELSE 0 END)")),
         metric("n", f"SUM(CASE WHEN {NAMED} THEN applications ELSE 0 END)"),
         metric("d", f"SUM(CASE WHEN {OVERRIDE} THEN applications ELSE 0 END)")]), 3, 18),
    C("kpi_signoffs", "Open sign-offs", "sign_offs", "handlebars", kpi(
        "Open sign-offs", value_line("{{open}}", "stages of the champion not yet signed"),
        [metric("open", "greatest(0, 4 - countIf(status = 'signed'))")], [CHAMPION]), 2, 18),

    C("kpi_evidence", "Decisions with full evidence", "mart_decision_reporting_daily", "handlebars", kpi(
        "Decisions with full evidence",
        value_line("{{pct}}%", "{{formatNumber n}} of {{formatNumber d}} decision records · evidence available"),
        [metric("pct", ratio("SUM(CASE WHEN evidence_status = 'available' THEN decision_record_count ELSE 0 END)",
                             "SUM(decision_record_count)")),
         metric("n", "SUM(CASE WHEN evidence_status = 'available' THEN decision_record_count ELSE 0 END)"),
         metric("d", "SUM(decision_record_count)")]), 2, 18),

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
        cond=[fill("status", "!=", "signed", "#FEF3E2")]) | {
        "adhoc_filters": [{"expressionType": "SQL", "clause": "WHERE", "sqlExpression": CHAMPION}]}, 6, 30),
    C("override_log", "Override log", "override_log", "table", table(
        [], [], raw_columns=["decided_at", "public_id", "override_direction", "recommendation", "final_disposition",
                             "reason_code", "decided_by_role"], order_by='["decided_at", false]', limit=50,
        cond=[fill("override_direction", "==", "low_side", "#FDECEE"),
              fill("override_direction", "==", "high_side", "#FEF3E2")]), 12, 36),
]

PENDING = Markdown(
    "pending", '<div class="crs-kpi"><div class="crs-kpi-label">Audit hash chain</div>'
               '<div class="crs-kpi-sub">Not published to BI yet. The daily check runs in the api-gateway namespace and alerts '
               'through the cluster; its result stays in the staff portal audit view, where each lookup is itself recorded.'
               '</div></div>', 2, 18)

DASHBOARD = Dashboard(
    key=KEY, title="Model governance and evidence", slug="crs-governance", roles=ROLES,
    question="Which model and policy made each decision, who approved them, and is the evidence complete?",
    rows=[
        [*CARDS[0:4], PENDING], [CARDS[4]], [CARDS[5], CARDS[6]], [CARDS[7]],
        [Markdown("footnote", '<p class="crs-note">No applicant names, ID numbers or contact data. Parity gap: largest '
                              'difference between training and serving on the golden set (limit 1e-5). The full trace '
                              'of one application, with the people involved, stays in the staff portal audit view.'
                              '</p>', 12, 6)],
    ],
    filters=[
        NativeFilter("period", "Period (UTC)", "time", default="Last month"),
        NativeFilter("model", "Model version", "select", "model_version",
                     ("model_versions", "sign_offs", "mart_override_matrix_daily")),
    ],
)
