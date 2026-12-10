"""Training-only descriptive diagnostics and validation feature ablations."""

import numpy as np
import pandas as pd
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import roc_auc_score
from sklearn.preprocessing import StandardScaler


def feature_profile(train, target):
    numeric = train.select_dtypes(include="number").replace([np.inf, -np.inf], np.nan)
    rows = numeric.sample(n=min(25000, len(numeric)), random_state=42)
    correlation = rows.corr(min_periods=500)
    upper = np.triu_indices(len(correlation), k=1)
    pairs = pd.DataFrame({
        "feature_a": correlation.columns[upper[0]],
        "feature_b": correlation.columns[upper[1]],
        "pearson_r": correlation.to_numpy()[upper],
    }).dropna()
    pairs["absolute_r"] = pairs.pearson_r.abs()
    profile = []
    for name in train:
        values = train[name].dropna()
        frequency = values.value_counts(normalize=True)
        profile.append({"feature": name, "missing_fraction": 1 - len(values) / len(train),
                        "dominant_observed_fraction": float(frequency.iloc[0]) if len(frequency) else None,
                        "distinct_observed": len(frequency)})
    variance = numeric.var()
    observed = numeric.notna().sum()
    within = numeric.groupby(target).var()
    group_counts = numeric.groupby(target).count()
    # Binary-group ANOVA effect size: fraction of observed variance attributable to class means.
    within_ss = ((group_counts - 1).clip(lower=0) * within).sum(min_count=1)
    total_ss = variance * (observed - 1)
    eta_squared = ((total_ss - within_ss) / total_ss.where(total_ss.gt(0))).clip(0, 1)
    effects = pd.DataFrame({"feature": numeric.columns, "eta_squared": eta_squared.values,
                            "variance": variance.values, "observed": observed.values})
    return {
        "train_rows": len(train), "correlation_sample_rows": len(rows),
        "top_correlations": pairs.nlargest(25, "absolute_r").to_dict(orient="records"),
        "correlations_above_0_95": int(pairs.absolute_r.ge(.95).sum()),
        "near_constant": sorted(
            (entry for entry in profile if (entry["dominant_observed_fraction"] or 0) >= .995),
            key=lambda entry: entry["dominant_observed_fraction"], reverse=True),
        "top_anova_effects": effects.dropna().nlargest(20, "eta_squared").to_dict(orient="records"),
    }


def logistic_influence(train, validation, y_train, y_validation):
    columns = ["EXT_SOURCE_1", "EXT_SOURCE_2", "EXT_SOURCE_3", "DAYS_BIRTH",
               "DAYS_EMPLOYED", "AMT_INCOME_TOTAL", "AMT_CREDIT", "AMT_ANNUITY",
               "annuity_to_income", "bureau_debt_ratio", "payment_late_rate"]
    observed = train[columns].replace([np.inf, -np.inf], np.nan)
    evaluation = validation[columns].replace([np.inf, -np.inf], np.nan)
    observed = observed.assign(DAYS_EMPLOYED=observed.DAYS_EMPLOYED.where(observed.DAYS_EMPLOYED.lt(0)))
    evaluation = evaluation.assign(DAYS_EMPLOYED=evaluation.DAYS_EMPLOYED.where(evaluation.DAYS_EMPLOYED.lt(0)))
    imputer = SimpleImputer(strategy="median", add_indicator=True)
    scaler = StandardScaler()
    x = scaler.fit_transform(imputer.fit_transform(observed))
    val = scaler.transform(imputer.transform(evaluation))
    y = y_train.to_numpy()
    model = LogisticRegression(C=1.0, max_iter=1000).fit(x, y)
    p = model.predict_proba(x)[:, 1]
    w = np.clip(p * (1 - p), 1e-10, None)
    design = np.column_stack([np.ones(len(x)), x])
    weighted = design * np.sqrt(w[:, None])
    information = weighted.T @ weighted + np.diag(np.r_[0.0, np.ones(x.shape[1])])
    leverage = np.einsum("ij,jk,ik->i", weighted, np.linalg.pinv(information), weighted)
    distance = ((y - p) ** 2 / w) * leverage / np.maximum(1 - leverage, 1e-10) ** 2
    n = max(1, len(x) // 100)
    influential = np.argsort(distance)[-n:]
    rng = np.random.default_rng(42)
    random = np.concatenate([
        rng.choice(np.flatnonzero(y == label), size=int((y[influential] == label).sum()), replace=False)
        for label in (0, 1)
    ])
    output = {}
    for name, removed in (("full", []), ("without_influential", influential), ("without_matched_random", random)):
        keep = np.ones(len(x), dtype=bool)
        keep[removed] = False
        candidate = LogisticRegression(C=1.0, max_iter=1000).fit(x[keep], y[keep])
        output[name] = {"validation_auc": roc_auc_score(y_validation, candidate.predict_proba(val)[:, 1]),
                        "removed_rows": len(removed), "removed_positives": int(y[removed].sum()),
                        "coefficient_l2_delta": float(np.linalg.norm(candidate.coef_ - model.coef_))}
    return {"features": columns, "top_leverage_p99": float(np.quantile(leverage, .99)),
            "near_fit_sensitivity": output}


def feature_ablations(features, target, train, validation, fit, full_model):
    names = features.columns
    groups = {
        "external_scores": names[names.str.startswith(("EXT_SOURCE_", "external_")) | names.str.contains("^EXT_SOURCE_2_vs_")],
        "bureau": names[names.str.startswith(("bureau_", "AMT_REQ_CREDIT_BUREAU_"))],
        "previous": names[names.str.startswith(("prev_", "previous_"))],
        "repayment": names[names.str.startswith(("payment_", "installment_", "last_installment_"))],
        "pos_and_cards": names[names.str.startswith(("pos_", "card_"))],
        "peer_ratios": names[names.str.contains("_vs_")],
    }
    y = target.loc[validation]
    reference = full_model.predict_proba(features.loc[validation])[:, 1]
    baseline = roc_auc_score(y, reference)
    rng = np.random.default_rng(42)
    by_label = [np.flatnonzero(y.to_numpy() == label) for label in (0, 1)]
    samples = [np.concatenate([rng.choice(group, size=len(group)) for group in by_label])
               for _ in range(100)]
    reference_samples = [roc_auc_score(y.iloc[s], reference[s]) for s in samples]
    effects = {}
    for group, columns in groups.items():
        subset = features.drop(columns=columns)
        fitted = fit(subset, target, train, validation, 5, 6)
        p = fitted.predict_proba(subset.loc[validation])[:, 1]
        auc = roc_auc_score(y, p)
        deltas = [roc_auc_score(y.iloc[s], p[s]) - a for s, a in zip(samples, reference_samples)]
        effects[group] = {"columns": len(columns), "validation_auc": auc, "delta_auc_when_removed": auc - baseline,
                          "paired_bootstrap_ci_95": np.quantile(deltas, [.025, .975]).tolist()}
    return {"full_validation_auc": baseline, "removed_one_group_at_a_time": effects}
