"""Offline fairness evaluation, proxy mutual-information scan, and governed model cards (E6 / O4 / NIST AI 100-1 §3.7).

Protected attributes (such as ``CODE_GENDER``) are excluded from model training via ``v2-no-gender`` but must still be
evaluated row-by-row on the held-out sample through an aligned ``audit_df`` that never enters ``fit()``.

Definitions
  approval_rate(g)     share of group g with predicted default probability < ``approve_below`` (default 0.25)
  dir(dimension)       min_g approval_rate(g) / max_g approval_rate(g) across eligible groups (n >= min_group_size)
  four_fifths_rule     EEOC / ECOA benchmark: DIR < 0.80 sets ``fairness_review_required = True``, requiring
                       explicit ``signoff.risk_management`` disposition before promotion to champion
  proxy_scan           normalized mutual information I(X_j; G) / H(G) against ``CODE_GENDER`` to surface proxy inputs
"""

from __future__ import annotations

import math
from typing import Any, Mapping, Optional, Sequence

import numpy as np
import pandas as pd

from validation import metrics as _metrics

FOUR_FIFTHS_FLOOR = 0.80
MIN_GROUP_SIZE = 30
PROXY_WARN_NMI = 0.05
FAIRNESS_REVIEW_TAG = "fairness_review_required"
DIR_GENDER_TAG = "dir_gender"


def _age_bands(X: pd.DataFrame) -> Optional[pd.Series]:
    if "AGE_YEARS" in X.columns:
        years = pd.to_numeric(X["AGE_YEARS"], errors="coerce")
    elif "DAYS_BIRTH" in X.columns:
        raw = pd.to_numeric(X["DAYS_BIRTH"], errors="coerce")
        years = (-raw / 365.25).where(raw < 0, raw / 365.25)
    else:
        return None
    return pd.cut(
        years,
        bins=[0.0, 25.0, 35.0, 55.0, 150.0],
        labels=["under_25", "25_to_34", "35_to_54", "55_plus"],
        right=False,
    ).astype("object")


def _income_bands(X: pd.DataFrame, q: int = 4) -> Optional[pd.Series]:
    if "AMT_INCOME_TOTAL" not in X.columns:
        return None
    col = pd.to_numeric(X["AMT_INCOME_TOTAL"], errors="coerce")
    if int(col.notna().sum()) < q * 2:
        return None
    try:
        binned = pd.qcut(col, q=q, duplicates="drop")
    except ValueError:
        return None
    codes = binned.cat.codes
    n_cats = len(binned.cat.categories)
    return codes.map(lambda i: f"q{i + 1}_of_{n_cats}" if i >= 0 else None)


def _group_dimension(
    groups: pd.Series,
    y_arr: np.ndarray,
    p_arr: np.ndarray,
    *,
    approve_below: float,
    min_group_size: int,
) -> dict[str, Any]:
    clean = pd.Series(groups).reset_index(drop=True)
    valid_mask = clean.notna() & (clean.astype(str).str.strip() != "")
    per_group: dict[str, dict[str, Any]] = {}
    eligible_rates: list[float] = []

    for label in sorted(clean[valid_mask].astype(str).unique()):
        mask = (clean.astype(str) == label).to_numpy() & valid_mask.to_numpy()
        n = int(mask.sum())
        bads = int(y_arr[mask].sum())
        approved = int((p_arr[mask] < approve_below).sum())
        app_rate = approved / n if n else 0.0
        entry: dict[str, Any] = {
            "n": n,
            "bads": bads,
            "bad_rate": round(bads / n, 6) if n else None,
            "approval_rate": round(app_rate, 6) if n else None,
            "mean_pred": round(float(p_arr[mask].mean()), 6) if n else None,
            "eligible_for_dir": n >= min_group_size,
        }
        if n >= 2 and 0 < bads < n:
            entry["auc"] = round(_metrics.auc(y_arr[mask], p_arr[mask]), 4)
        else:
            entry["auc"] = None
        if n >= min_group_size:
            eligible_rates.append(app_rate)
        per_group[label] = entry

    dir_value: Optional[float] = None
    if len(eligible_rates) >= 2:
        hi = max(eligible_rates)
        lo = min(eligible_rates)
        dir_value = round(lo / hi, 4) if hi > 0 else (1.0 if lo == 0 else 0.0)

    return {
        "groups": per_group,
        "disparate_impact_ratio": dir_value,
        "below_four_fifths": bool(dir_value is not None and dir_value < FOUR_FIFTHS_FLOOR),
    }


def _normalized_mi(feature: pd.Series, target: pd.Series, max_bins: int = 10) -> float:
    mask = target.notna() & (target.astype(str).str.strip() != "")
    if int(mask.sum()) < 20:
        return 0.0
    g = target[mask].astype(str)
    g_probs = g.value_counts(normalize=True)
    h_g = -sum(float(p) * math.log(float(p)) for p in g_probs if p > 0)
    if h_g <= 1e-12:
        return 0.0

    f = feature[mask]
    if pd.api.types.is_numeric_dtype(f):
        num = pd.to_numeric(f, errors="coerce")
        if int(num.notna().sum()) >= max_bins:
            try:
                discretized = pd.qcut(num, q=min(max_bins, int(num.nunique())), duplicates="drop").astype(str)
                discretized = discretized.where(num.notna(), "__MISSING__")
            except ValueError:
                discretized = num.fillna("__MISSING__").astype(str)
        else:
            discretized = num.fillna("__MISSING__").astype(str)
    else:
        discretized = f.fillna("__MISSING__").astype(str)

    joint = pd.crosstab(discretized, g, normalize=True)
    f_marg = joint.sum(axis=1)
    g_marg = joint.sum(axis=0)
    mi = 0.0
    for row_key in joint.index:
        for col_key in joint.columns:
            p_xy = float(joint.loc[row_key, col_key])
            if p_xy > 0:
                denom = float(f_marg[row_key]) * float(g_marg[col_key])
                if denom > 0:
                    mi += p_xy * math.log(p_xy / denom)
    return round(max(0.0, min(1.0, mi / h_g)), 4)


def proxy_scan(X: pd.DataFrame, protected: Optional[pd.Series], *, warn_nmi: float = PROXY_WARN_NMI) -> dict[str, Any]:
    """Rank model inputs by normalized mutual information I(X_j; G) / H(G) with a protected attribute."""
    if protected is None or len(protected) != len(X):
        return {"available": False, "warn_threshold_nmi": warn_nmi, "flagged": [], "scores": {}}
    clean_X = X.reset_index(drop=True)
    clean_g = pd.Series(protected).reset_index(drop=True)
    scores = {str(col): _normalized_mi(clean_X[col], clean_g) for col in clean_X.columns}
    ranked = dict(sorted(scores.items(), key=lambda kv: kv[1], reverse=True))
    flagged = [name for name, score in ranked.items() if score >= warn_nmi]
    return {"available": True, "warn_threshold_nmi": warn_nmi, "flagged": flagged, "scores": ranked}


def evaluate_fairness(
    y_true: Sequence[int],
    y_proba: Sequence[float],
    X_model: pd.DataFrame,
    audit_df: Optional[pd.DataFrame] = None,
    *,
    approve_below: float = 0.25,
    min_group_size: int = MIN_GROUP_SIZE,
) -> dict[str, Any]:
    """Compute subgroup approval/performance parity and proxy scan without exposing protected inputs to training."""
    y_arr = np.asarray(y_true, dtype=int)
    p_arr = np.asarray(y_proba, dtype=float)
    X_reset = X_model.reset_index(drop=True)
    dimensions: dict[str, dict[str, Any]] = {}

    gender_series: Optional[pd.Series] = None
    if audit_df is not None and "CODE_GENDER" in audit_df.columns and len(audit_df) == len(X_reset):
        raw_gender = audit_df["CODE_GENDER"].reset_index(drop=True)
        gender_series = raw_gender.where(~raw_gender.astype(str).isin(["XNA", "None", "nan", ""]), None)
        dimensions["gender"] = _group_dimension(
            gender_series, y_arr, p_arr, approve_below=approve_below, min_group_size=min_group_size
        )

    age = _age_bands(X_reset)
    if age is not None:
        dimensions["age_band"] = _group_dimension(
            age, y_arr, p_arr, approve_below=approve_below, min_group_size=min_group_size
        )

    income = _income_bands(X_reset)
    if income is not None:
        dimensions["income_band"] = _group_dimension(
            income, y_arr, p_arr, approve_below=approve_below, min_group_size=min_group_size
        )

    dirs = [d["disparate_impact_ratio"] for d in dimensions.values() if d["disparate_impact_ratio"] is not None]
    dir_gender = dimensions.get("gender", {}).get("disparate_impact_ratio")
    min_dir = min(dirs) if dirs else None
    review_required = any(d["below_four_fifths"] for d in dimensions.values())
    proxies = proxy_scan(X_reset, gender_series)

    return {
        "schema_version": 1,
        "approve_below": approve_below,
        "four_fifths_floor": FOUR_FIFTHS_FLOOR,
        "min_group_size": min_group_size,
        "n": int(len(y_arr)),
        "overall_approval_rate": round(float((p_arr < approve_below).mean()), 6) if len(p_arr) else None,
        "overall_bad_rate": round(float(y_arr.mean()), 6) if len(y_arr) else None,
        "dir_gender": dir_gender,
        "min_disparate_impact_ratio": min_dir,
        "fairness_review_required": review_required,
        "dimensions": dimensions,
        "proxy_scan": proxies,
    }


def tags_for_version(report: Mapping[str, Any]) -> dict[str, str]:
    tags = {FAIRNESS_REVIEW_TAG: "true" if report.get("fairness_review_required") else "false"}
    if report.get("dir_gender") is not None:
        tags[DIR_GENDER_TAG] = f"{float(report['dir_gender']):.4f}"
    return tags


def render_threshold_policy(
    y_true: Sequence[int],
    y_proba: Sequence[float],
    *,
    approve_below: float = 0.25,
    reject_above: float = 0.35,
    eval_threshold: float = 0.30,
    lgd: float = 0.65,
    margin_rate: float = 0.12,
) -> str:
    """Render governed expected-loss rationale for the three-band credit policy (E6 / O3)."""
    y_arr = np.asarray(y_true, dtype=int)
    p_arr = np.asarray(y_proba, dtype=float)
    n = max(len(y_arr), 1)
    rows_md = []
    for tau in (0.15, 0.20, approve_below, eval_threshold, reject_above, 0.45):
        approved = p_arr < tau
        fn_share = float(((y_arr == 1) & approved).sum()) / n
        fp_share = float(((y_arr == 0) & ~approved).sum()) / n
        el_per_unit = fn_share * lgd + fp_share * margin_rate
        rows_md.append(
            f"| `{tau:.2f}` | `{float(approved.mean()):.3f}` | `{fn_share:.4f}` | `{fp_share:.4f}` | `{el_per_unit:.4f}` |"
        )
    breakeven = margin_rate / (lgd + margin_rate)
    return "\n".join([
        "# Decision Threshold & Three-Band Policy Rationale",
        "",
        "## 1. Cost Assumptions",
        f"- **Loss Given Default (`LGD`)**: `{lgd:.2f}` of exposure on an approved default (`FN`).",
        f"- **Foregone Net Interest Margin (`r_margin`)**: `{margin_rate:.2f}` on a declined good loan (`FP`).",
        f"- **Theoretical break-even PD (`r_margin / (LGD + r_margin)`)**: `{breakeven:.3f}`.",
        "",
        "## 2. Active Three-Band Policy (`ADR-0024` / `E5`)",
        f"- **Auto-Approve**: `P(default) < {approve_below:.2f}` (thick file & input coverage >= 0.60).",
        f"- **Manual Underwriting (`UNDER_REVIEW`)**: `{approve_below:.2f} <= P(default) <= {reject_above:.2f}`, plus thin/no-hit files and incomplete inputs (Siddiqi: marginal risk goes to human underwriters).",
        f"- **Auto-Reject**: `P(default) > {reject_above:.2f}` (accompanied by up to 4 TreeSHAP adverse-action reason codes).",
        "",
        "## 3. Expected Loss Curve on Holdout (per unit exposure)",
        "| Cutoff `tau` | Approval Share | Missed-Default Share (`FN`) | Declined-Good Share (`FP`) | Expected Cost `FN*LGD + FP*r` |",
        "|---:|---:|---:|---:|---:|",
        *rows_md,
        "",
    ])


def render_model_card(
    *,
    model_name: str,
    model_type: str,
    feature_set_version: str,
    feature_set_sha256: str,
    n_features: int,
    protected_excluded: Sequence[str],
    dataset_digest: str,
    train_rows: int,
    holdout_rows: int,
    metrics_summary: Mapping[str, float],
    fairness_report: Mapping[str, Any],
    approve_below: float = 0.25,
    reject_above: float = 0.35,
    git_commit: str = "unknown",
) -> str:
    """Render the per-version governed Markdown Model Card (E6 §5)."""
    dim_lines = []
    for dim_name, dim_data in fairness_report.get("dimensions", {}).items():
        ratio = dim_data.get("disparate_impact_ratio")
        ratio_str = f"{ratio:.4f}" if ratio is not None else "n/a"
        flag = "REVIEW REQUIRED (< 0.80)" if dim_data.get("below_four_fifths") else "within 0.80 floor"
        dim_lines.append(f"### Dimension: `{dim_name}` (DIR = `{ratio_str}`, {flag})")
        dim_lines.append("| Group | N | Bad Rate | Approval Rate (`< approve_below`) | Holdout AUC |")
        dim_lines.append("|---|---:|---:|---:|---:|")
        for grp, gstats in dim_data.get("groups", {}).items():
            br = f"{gstats['bad_rate']:.4f}" if gstats.get("bad_rate") is not None else "n/a"
            ar = f"{gstats['approval_rate']:.4f}" if gstats.get("approval_rate") is not None else "n/a"
            g_auc = f"{gstats['auc']:.4f}" if gstats.get("auc") is not None else "n/a"
            dim_lines.append(f"| `{grp}` | {gstats['n']} | {br} | {ar} | {g_auc} |")
        dim_lines.append("")

    proxies = fairness_report.get("proxy_scan", {})
    flagged_proxies = proxies.get("flagged") or []
    proxy_text = (
        f"Flagged inputs with NMI >= {proxies.get('warn_threshold_nmi', PROXY_WARN_NMI)}: `{flagged_proxies}`."
        if proxies.get("available") and flagged_proxies
        else ("No model input exceeded the proxy NMI threshold." if proxies.get("available") else "Protected audit column unavailable on this sample.")
    )

    return "\n".join([
        f"# Model Card — `{model_name}` (`{model_type}`)",
        "",
        "## 1. Intended Use & Out-of-Scope Uses",
        "- **Intended use**: Automated probability-of-default (`PD`) estimation for consumer installment loan intake, driving three-band triage (`APPROVE`, `UNDER_REVIEW`, `REJECT`).",
        "- **Out-of-scope**: Thin/no-hit credit bureau files (`BUREAU_TOTAL_COUNT < 2`, routed to manual review per `ADR-0024`), commercial lending, or autonomous credit limit assignment.",
        "",
        "## 2. Training & Holdout Data Lineage (`ADR-0016`)",
        f"- **Dataset digest**: `{dataset_digest}`",
        f"- **Train rows**: `{train_rows}` | **Holdout rows**: `{holdout_rows}` | **Holdout bad rate**: `{fairness_report.get('overall_bad_rate')}`",
        f"- **Code commit**: `{git_commit}`",
        "",
        "## 3. Feature Contract & Protected Attribute Exclusion (`E2` / `E6`)",
        f"- **Feature set**: `{feature_set_version}` (`sha256: {feature_set_sha256}`, `{n_features}` inputs).",
        f"- **Excluded protected attributes**: `{list(protected_excluded) or ['CODE_GENDER']}` (never passed to `fit()`).",
        f"- **Proxy scan**: {proxy_text}",
        "",
        "## 4. Holdout Discrimination & Calibration",
        f"- **ROC-AUC**: `{metrics_summary.get('auc', 0.0):.4f}` | **PR-AUC**: `{metrics_summary.get('aucpr', 0.0):.4f}`",
        f"- **Brier score**: `{metrics_summary.get('brier', 0.0):.4f}` | **ECE**: `{metrics_summary.get('ece', 0.0):.4f}`",
        "",
        "## 5. Subgroup Fairness & Disparate Impact (`O4`)",
        f"- **Gender DIR (`dir_gender`)**: `{fairness_report.get('dir_gender')}`",
        f"- **Minimum DIR across dimensions**: `{fairness_report.get('min_disparate_impact_ratio')}`",
        f"- **Risk-owner fairness review required (`< 0.80`)**: `{fairness_report.get('fairness_review_required')}`",
        "",
        *dim_lines,
        "## 6. Decision Bands & Limitations",
        f"- **Bands**: Approve `< {approve_below:.2f}`, Review `[{approve_below:.2f}, {reject_above:.2f}]`, Reject `> {reject_above:.2f}` (see `threshold_policy.md`).",
        "- **Known limitations**: Trained on financed historical applicants only (survivorship/reject-inference bias; Ehrhardt et al.). Out-of-time validation requires timestamped loan performance cohorts.",
        "",
    ])


def log_to_mlflow(
    mlflow: Any,
    fairness_report: Mapping[str, Any],
    model_card_md: str,
    threshold_policy_md: str,
    *,
    artifact_path: str = "validation",
) -> None:
    mlflow.log_dict(dict(fairness_report), f"{artifact_path}/fairness.json")
    mlflow.log_text(model_card_md, "model_card.md")
    mlflow.log_text(threshold_policy_md, "threshold_policy.md")
    if fairness_report.get("dir_gender") is not None:
        mlflow.log_metric("val_dir_gender", float(fairness_report["dir_gender"]))
    if fairness_report.get("min_disparate_impact_ratio") is not None:
        mlflow.log_metric("val_min_dir", float(fairness_report["min_disparate_impact_ratio"]))
    mlflow.set_tags(tags_for_version(fairness_report))
