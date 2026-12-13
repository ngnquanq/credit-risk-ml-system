"""The dataset contract: every table the dashboards read, with its columns.

Names and columns follow the build brief. No column here may carry personal data; the one place an application
reference appears is `override_log.public_id`, which is the opaque public id, never a name or national id.
"""

from dataclasses import dataclass
import os
import re
from typing import Optional

OPS = "ops"      # PostgreSQL operations database, read-only role crs_superset_reader
CH = "clickhouse"  # ClickHouse, user superset_bi (SELECT only)

TEXT, INT, NUM, DATE, TS = "TEXT", "BIGINT", "NUMERIC", "DATE", "TIMESTAMP"


REPORTING_ENVIRONMENT = os.getenv("REPORTING_ENVIRONMENT", "dev")
if not re.fullmatch(r"[A-Za-z0-9_-]+", REPORTING_ENVIRONMENT):
    raise ValueError("invalid REPORTING_ENVIRONMENT")
CURRENT_ROLES = (
    "SELECT role, model_version, activated_at FROM model_monitoring.model_role_assignments FINAL "
    f"WHERE environment = '{REPORTING_ENVIRONMENT}' AND model_version IS NOT NULL"
)


@dataclass(frozen=True)
class Col:
    name: str
    type: str = TEXT
    dttm: bool = False


@dataclass(frozen=True)
class Dataset:
    key: str
    database: str
    schema: str
    table: str
    columns: tuple
    main_dttm: Optional[str] = None
    optional: bool = False  # skipped (with its charts) when the table does not exist yet

    @property
    def final(self):
        """ReplacingMergeTree tables written by jobs: a re-publication leaves duplicates until a merge, so read FINAL."""
        return self.database == CH and self.schema == "model_monitoring"

    @property
    def virtual_sql(self):
        if not self.final:
            if self.key == "mart_challenger_impact_daily":
                return """WITH paired AS (
                    SELECT decision_date, model_version, challenger_version,
                           sum(applications) AS paired_applications,
                           sumIf(applications, challenger_decision = 'approve') AS challenger_approvals,
                           sumIf(applications, challenger_decision = 'reject') AS challenger_rejections,
                           sumIf(applications, champion_decision = 'approve') AS champion_approvals
                    FROM application_mart.mart_challenger_swap_daily
                    GROUP BY decision_date, model_version, challenger_version
                ), eligible AS (
                    SELECT decision_date, model_version, sum(approved + rejected) AS eligible_champion_applications
                    FROM application_mart.mart_decision_mix_daily
                    GROUP BY decision_date, model_version
                )
                SELECT paired.*, eligible.eligible_champion_applications
                FROM paired
                LEFT JOIN eligible USING (decision_date, model_version)"""
            return None
        source = f"{self.schema}.{self.table} FINAL"
        query = f"SELECT * FROM {source}"
        if self.key in {"model_stability_bins_daily", "model_feature_stability_daily"}:
            query += f" WHERE report_date = (SELECT max(report_date) FROM {source})"
        if self.key == "active_champion":
            return f"SELECT model_version, activated_at FROM ({CURRENT_ROLES}) WHERE role = 'champion'"
        if self.key == "model_versions":
            return f"""SELECT versions.model_version AS model_version, versions.auc, versions.gini, versions.ks,
                              versions.feature_set_name, versions.feature_set_sha256, versions.validated_by,
                              versions.validated_at, versions.parity_gap, versions.validation_evidence,
                              champion.activated_at AS activated_at,
                              coalesce(requested_champion.model_version = versions.model_version, 0) AS requested_champion,
                              coalesce(requested_challenger.model_version = versions.model_version, 0) AS requested_challenger
                       FROM ({query}) AS versions
                       LEFT JOIN ({CURRENT_ROLES}) AS champion
                           ON champion.model_version = versions.model_version AND champion.role = 'champion'
                       LEFT JOIN ({CURRENT_ROLES}) AS requested_champion
                           ON requested_champion.model_version = versions.model_version
                              AND requested_champion.role = 'requested_champion'
                       LEFT JOIN ({CURRENT_ROLES}) AS requested_challenger
                           ON requested_challenger.model_version = versions.model_version
                              AND requested_challenger.role = 'requested_challenger'"""
        if self.key in {"sign_offs", "policy_strategy_curve", "policy_recommendation"}:
            query += f" WHERE model_version IN (SELECT model_version FROM ({CURRENT_ROLES}) WHERE role = 'champion')"
        if self.key in {"policy_strategy_curve", "policy_recommendation"}:
            query += (" AND model_version IN (SELECT model_version FROM model_monitoring.model_versions FINAL"
                      " WHERE coalesce(validation_evidence, '') != 'tuning_exposed')")
        return query

    @property
    def column_names(self):
        return [c.name for c in self.columns]


def _d(key, database, schema, table, cols, main=None, optional=False):
    return Dataset(key, database, schema, table, tuple(cols), main, optional)


DATASETS = {d.key: d for d in (
    _d("submission_hourly", OPS, "reporting", "submission_hourly",
       [Col("submission_hour", TS, True), Col("channel"), Col("branch_id"), Col("submissions", INT)], "submission_hour"),
    _d("submission_daily", OPS, "reporting", "submission_daily",
       [Col("submission_date", DATE, True), Col("channel"), Col("branch_id"), Col("submissions", INT),
        Col("last_submission_at", TS)], "submission_date"),
    _d("review_queue_now", OPS, "reporting", "review_queue_now",
       [Col("age_bucket"), Col("bucket_order", INT), Col("applications", INT), Col("oldest_wait_seconds", INT),
        Col("reason")]),
    _d("time_to_decision_daily", OPS, "reporting", "time_to_decision_daily",
       [Col("decision_date", DATE, True), Col("lane"), Col("decided", INT), Col("p50_seconds", NUM),
        Col("p90_seconds", NUM), Col("p99_seconds", NUM), Col("over_target", INT), Col("target_seconds", INT)],
       "decision_date"),
    _d("decision_outcomes_daily", OPS, "reporting", "decision_outcomes_daily",
       [Col("decision_date", DATE, True), Col("channel"), Col("branch_id"), Col("decided", INT),
        Col("automated", INT), Col("approved", INT), Col("rejected", INT), Col("manual_review", INT),
        Col("scoring_unavailable", INT), Col("errors", INT)], "decision_date"),
    _d("freshness", OPS, "reporting", "freshness", [Col("source"), Col("as_of", TS)]),

    _d("mart_decision_mix_daily", CH, "application_mart", "mart_decision_mix_daily",
       [Col("decision_date", DATE, True), Col("model_version"), Col("channel"), Col("bureau_segment"),
        Col("decided", INT), Col("approved", INT), Col("rejected", INT), Col("manual_review", INT),
        Col("with_coverage", INT), Col("coverage_sum", NUM)], "decision_date"),
    _d("mart_final_score_daily", CH, "application_mart", "mart_final_score_daily",
       [Col("decision_date", DATE, True), Col("model_version"), Col("score_bin_order", INT), Col("score_range"),
        Col("applicants", INT), Col("approved", INT), Col("manual_review", INT), Col("low_side_overrides", INT),
        Col("high_side_overrides", INT)], "decision_date"),
    _d("mart_override_matrix_daily", CH, "application_mart", "mart_override_matrix_daily",
       [Col("decision_date", DATE, True), Col("model_version"), Col("recommendation"), Col("final_disposition"),
        Col("override_direction"), Col("applications", INT), Col("top_reason_code")], "decision_date"),
    # Referral decisions against the model's lean (staff cannot reverse an automated approve or reject, so classic
    # overrides are structurally zero). Optional until the mart is deployed.
    _d("mart_review_outcomes_daily", CH, "application_mart", "mart_review_outcomes_daily",
       [Col("decision_date", DATE, True), Col("model_version"), Col("channel"), Col("model_lean"),
        Col("final_disposition"), Col("applications", INT), Col("top_reason_code")], "decision_date", optional=True),
    # Champion against challenger on the same applications (shadow, Siddiqi ch. 10 pp. 217-221). Optional until built.
    _d("mart_challenger_swap_daily", CH, "application_mart", "mart_challenger_swap_daily",
       [Col("decision_date", DATE, True), Col("model_version"), Col("challenger_version"), Col("champion_decision"),
        Col("challenger_decision"), Col("swap_class"), Col("applications", INT), Col("champion_score_sum", NUM),
        Col("challenger_score_sum", NUM)], "decision_date", optional=True),
    _d("mart_challenger_impact_daily", CH, "application_mart", "mart_challenger_swap_daily",
       [Col("decision_date", DATE, True), Col("model_version"), Col("challenger_version"),
        Col("paired_applications", INT), Col("challenger_approvals", INT), Col("challenger_rejections", INT),
        Col("champion_approvals", INT), Col("eligible_champion_applications", INT)], "decision_date", optional=True),
    _d("mart_challenger_agreement_daily", CH, "application_mart", "mart_challenger_agreement_daily",
       [Col("decision_date", DATE, True), Col("model_version"), Col("challenger_version"), Col("pairs", INT),
        Col("rank_correlation", NUM), Col("mean_abs_score_gap", NUM), Col("same_decision", INT)], "decision_date",
       optional=True),
    _d("mart_reason_codes_daily", CH, "application_mart", "mart_reason_codes_daily",
       [Col("decision_date", DATE, True), Col("model_version"), Col("outcome"), Col("reason_code"),
        Col("decisions_with_reason", INT), Col("decisions_in_outcome", INT)], "decision_date"),

    _d("mart_decision_reporting_daily", CH, "application_mart", "mart_decision_reporting_daily",
       [Col("recorded_date", DATE, True), Col("record_kind"), Col("evidence_status"),
        Col("decision_record_count", INT)], "recorded_date"),

    _d("model_stability_bins_daily", CH, "model_monitoring", "model_stability_bins_daily",
       [Col("report_date", DATE, True), Col("model_version"), Col("bin_order", INT), Col("score_range"),
        Col("expected_pct", NUM), Col("actual_pct", NUM), Col("index_value", NUM)], "report_date"),
    _d("model_monitoring_summary_daily", CH, "model_monitoring", "model_monitoring_summary_daily",
       [Col("report_date", DATE, True), Col("model_version"), Col("events", INT), Col("score_psi", NUM),
        Col("shadow_version"), Col("shadow_psi", NUM), Col("band_agreement", NUM), Col("input_missing_rate", NUM),
        Col("low_side_overrides", INT), Col("high_side_overrides", INT), Col("reviewed", INT),
        # ADR-0024: PSI/CSI use eligible decisions only (thick file or full coverage); coverage and segment mix beside
        Col("eligible_share", NUM), Col("mean_feature_coverage", NUM), Col("segment_thick_share", NUM),
        Col("segment_thin_share", NUM), Col("segment_no_hit_share", NUM)], "report_date"),
    _d("model_feature_stability_daily", CH, "model_monitoring", "model_feature_stability_daily",
       [Col("report_date", DATE, True), Col("model_version"), Col("feature"), Col("csi", NUM),
        Col("missing_rate", NUM), Col("dev_missing_rate", NUM)], "report_date"),
    _d("model_dev_gains", CH, "model_monitoring", "model_dev_gains",
       [Col("model_version"), Col("decile", INT), Col("applications", INT), Col("bads", INT), Col("bad_rate", NUM),
        Col("cum_bad_pct", NUM), Col("cum_good_pct", NUM)]),
    _d("model_dev_summary", CH, "model_monitoring", "model_dev_summary",
       [Col("model_version"), Col("population"), Col("applications", INT), Col("auc", NUM), Col("gini", NUM),
        Col("ks", NUM)]),
    _d("active_champion", CH, "model_monitoring", "model_role_assignments",
       [Col("model_version"), Col("activated_at", TS)]),
    _d("model_versions", CH, "model_monitoring", "model_versions",
       [Col("model_version"), Col("requested_champion", INT), Col("requested_challenger", INT), Col("auc", NUM), Col("gini", NUM), Col("ks", NUM),
        Col("feature_set_name"), Col("feature_set_sha256"), Col("validated_by"), Col("validated_at", TS),
        Col("activated_at", TS), Col("parity_gap", NUM), Col("validation_evidence")]),
    _d("reporting_thresholds", CH, "model_monitoring", "reporting_thresholds",
       [Col("measure"), Col("investigate", NUM), Col("act", NUM), Col("agreed_by"), Col("agreed_at", TS)]),
    _d("sign_offs", CH, "model_monitoring", "sign_offs",
       [Col("model_version"), Col("stage"), Col("status"), Col("signed_at", TS)]),

    _d("policy_versions", CH, "model_monitoring", "policy_versions",
       [Col("policy_version"), Col("approve_below", NUM), Col("reject_above", NUM), Col("effective_from", DATE),
        Col("signed_off_by"), Col("is_signed", INT)], optional=True),
    _d("policy_strategy_curve", CH, "model_monitoring", "policy_strategy_curve",
       [Col("model_version"), Col("cutoff", NUM), Col("approve_rate", NUM), Col("bad_rate_approved", NUM),
        Col("refer_rate", NUM)], optional=True),
    _d("policy_recommendation", CH, "model_monitoring", "policy_recommendation",
       [Col("model_version"), Col("anchor"), Col("approve_below", NUM), Col("reject_above", NUM),
        Col("approve_rate", NUM), Col("bad_rate_approved", NUM), Col("refer_rate", NUM), Col("policy_version"),
        Col("policy_signed", NUM)], optional=True),

    # Governance override log (014; `kind` from 016). Skipped until the Postgres view exists.
    _d("override_log", OPS, "reporting", "override_log",
       [Col("decided_at", TS, True), Col("public_id"), Col("override_direction"), Col("recommendation"),
        Col("final_disposition"), Col("reason_code"), Col("decided_by_role"), Col("kind")], "decided_at",
       optional=True),
)}

# Column name fragments that would mean personal data. A unit test fails when one appears in DATASETS.
PII_FRAGMENTS = (
    "name", "citizen", "national", "phone", "mobile", "email", "address", "birth", "dob", "gender", "sex",
    "document", "passport", "id_number", "ssn", "tax_id", "applicant_id", "customer_id", "user_id",
)
# Columns that look like they match a fragment but are reasons, models or feature labels, not people.
PII_ALLOWED = frozenset({"feature_set_name", "channel"})
