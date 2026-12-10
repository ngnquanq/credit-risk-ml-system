"""Run application-only experiments against the fixed laboratory holdout."""

import argparse
import hashlib
import json
import time
from pathlib import Path

import numpy as np
import pandas as pd
from sklearn.base import clone
from sklearn.metrics import average_precision_score, brier_score_loss, roc_auc_score
from sklearn.model_selection import train_test_split

from baseline import logistic_pipeline


def profile_history(data, dev):
    specs = {
        "bureau": ("SK_ID_BUREAU", "SK_ID_CURR", "DAYS_CREDIT"),
        "bureau_balance": ("SK_ID_BUREAU", None, "MONTHS_BALANCE"),
        "previous_application": ("SK_ID_PREV", "SK_ID_CURR", "DAYS_DECISION"),
        "POS_CASH_balance": ("SK_ID_PREV", "SK_ID_CURR", "MONTHS_BALANCE"),
        "credit_card_balance": ("SK_ID_PREV", "SK_ID_CURR", "MONTHS_BALANCE"),
        "installments_payments": ("SK_ID_PREV", "SK_ID_CURR", "DAYS_ENTRY_PAYMENT"),
    }
    bureau = pd.read_csv(data / "bureau.csv", usecols=["SK_ID_BUREAU", "SK_ID_CURR"])
    bureau = bureau.set_index("SK_ID_BUREAU", verify_integrity=True)["SK_ID_CURR"]
    summary = {}
    for table, (account, applicant, time_column) in specs.items():
        columns = [account, time_column]
        if applicant is not None:
            columns.append(applicant)
        rows = pd.read_csv(data / f"{table}.csv", usecols=columns)
        owners = rows[applicant] if applicant is not None else rows[account].map(bureau)
        dev_rows = rows.loc[owners.isin(dev)]
        timing = dev_rows[time_column]
        summary[table] = {
            "dev_rows": len(dev_rows),
            "dev_accounts": dev_rows[account].nunique(),
            "dev_applicants": owners.loc[dev_rows.index].nunique(),
            "time_column": time_column,
            "missing_time_rows": int(timing.isna().sum()),
            "zero_time_rows": int(timing.eq(0).sum()),
            "positive_time_rows": int(timing.gt(0).sum()),
        }
    return summary


def history_flags(data, applicants):
    previous = pd.read_csv(
        data / "previous_application.csv",
        usecols=["SK_ID_CURR", "DAYS_DECISION", "NAME_CONTRACT_STATUS"],
    )
    bureau = pd.read_csv(data / "bureau.csv", usecols=["SK_ID_CURR", "DAYS_CREDIT"])
    payments = pd.read_csv(
        data / "installments_payments.csv",
        usecols=["SK_ID_CURR", "DAYS_ENTRY_PAYMENT", "AMT_PAYMENT"],
    )
    prior_payment = payments.loc[
        payments["DAYS_ENTRY_PAYMENT"].lt(0) & payments["AMT_PAYMENT"].gt(0), "SK_ID_CURR"
    ]
    prior_approved = previous.loc[
        previous["DAYS_DECISION"].lt(0) & previous["NAME_CONTRACT_STATUS"].eq("Approved"),
        "SK_ID_CURR",
    ]
    prior_bureau = bureau.loc[bureau["DAYS_CREDIT"].lt(0), "SK_ID_CURR"]
    return pd.DataFrame({
        "prior_approved": applicants.isin(prior_approved),
        "prior_payment": applicants.isin(prior_payment),
        "external": applicants.isin(prior_bureau),
    }, index=applicants)


def evaluate_history_segments(flags, train, validation, holdout, features, target, probabilities, model):
    source_flags = flags.loc[holdout]
    internal = source_flags[["prior_approved", "prior_payment"]].any(axis=1).to_numpy()
    external = flags.loc[holdout, "external"].to_numpy()
    labels = target.loc[holdout]
    observed = flags.any(axis=1)
    routed = np.empty(len(holdout))
    for has_history in (False, True):
        fit_ids = train[observed.loc[train].to_numpy() == has_history]
        val_ids = validation[observed.loc[validation].to_numpy() == has_history]
        mask = observed.loc[holdout].to_numpy() == has_history
        specialist = clone(model)
        specialist.fit(
            features.loc[fit_ids], target.loc[fit_ids],
            eval_set=[(features.loc[val_ids], target.loc[val_ids])], verbose=False,
        )
        routed[mask] = specialist.predict_proba(features.loc[holdout[mask]])[:, 1]
    masks = {
        "neither_observed": ~internal & ~external,
        "any_observed": internal | external,
        "internal_only": internal & ~external,
        "prior_bureau_only": ~internal & external,
        "both_observed": internal & external,
        "all": np.ones(len(holdout), dtype=bool),
    }
    summary = {}
    for segment, mask in masks.items():
        y = labels.iloc[mask]
        p = probabilities[mask]
        summary[segment] = {
            "rows": len(y), "positives": int(y.sum()), "default_rate": y.mean(),
            "mean_prediction": float(p.mean()), "roc_auc": roc_auc_score(y, p),
            "average_precision": average_precision_score(y, p),
            "brier": brier_score_loss(y, p),
            "specialist_mean_prediction": routed[mask].mean(),
            "specialist_roc_auc": roc_auc_score(y, routed[mask]),
            "specialist_average_precision": average_precision_score(y, routed[mask]),
            "specialist_brier": brier_score_loss(y, routed[mask]),
        }
    approved = source_flags["prior_approved"]
    payment = source_flags["prior_payment"]
    return {
        "scores": summary,
        "source_counts": {
            "prior_approved": int(approved.sum()),
            "prior_payment": int(payment.sum()),
            "both_internal_sources": int((approved & payment).sum()),
            "payment_without_approval_record": int((payment & ~approved).sum()),
            "prior_bureau": int(source_flags["external"].sum()),
        },
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--holdout", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()

    source = args.data / "application_train.csv"
    with source.open("rb") as stream:
        source_sha256 = hashlib.file_digest(stream, "sha256").hexdigest()
    holdout_ids = pd.read_csv(args.holdout)["SK_ID_CURR"]
    frame = pd.read_csv(source).set_index("SK_ID_CURR", verify_integrity=True)
    if not holdout_ids.is_unique or not holdout_ids.isin(frame.index).all():
        raise ValueError("Holdout must contain unique IDs present in the source")
    target = frame.pop("TARGET")
    features = frame.drop(columns="CODE_GENDER")
    dev = features.index[~features.index.isin(holdout_ids)]
    train, validation = train_test_split(
        dev, test_size=0.2, random_state=42, stratify=target.loc[dev]
    )
    categorical = features.select_dtypes(include="object").columns
    for name in categorical:
        categories = pd.Index(features.loc[train, name].dropna().unique()).sort_values()
        features[name] = pd.Categorical(features[name], categories=categories)

    raw_dev = frame.loc[dev, features.columns]
    eda = pd.DataFrame({
        "feature": raw_dev.columns,
        "dtype": raw_dev.dtypes.astype(str).values,
        "missing_fraction": raw_dev.isna().mean().values,
        "distinct_non_missing": raw_dev.nunique().values,
        "default_rate_when_missing": [
            target.loc[raw_dev.index[raw_dev[name].isna()]].mean() for name in raw_dev
        ],
        "default_rate_when_present": [
            target.loc[raw_dev.index[raw_dev[name].notna()]].mean() for name in raw_dev
        ],
    }).sort_values("missing_fraction", ascending=False)

    import xgboost as xgb

    model = xgb.XGBClassifier(
        device="cuda", tree_method="hist", enable_categorical=True,
        objective="binary:logistic", eval_metric="auc", n_estimators=1500,
        learning_rate=0.05, max_depth=5, min_child_weight=5, subsample=0.8,
        colsample_bytree=0.8, reg_lambda=1.0, reg_alpha=0.0, max_bin=256,
        random_state=42, early_stopping_rounds=50, n_jobs=6,
    )
    start = time.monotonic()
    model.fit(features.loc[train], target.loc[train],
              eval_set=[(features.loc[validation], target.loc[validation])], verbose=False)
    config = json.loads(model.get_booster().save_config())
    device = config["learner"]["generic_param"]["device"]
    if not device.startswith("cuda"):
        raise RuntimeError(f"Expected CUDA fit, got {device}")

    predictions = model.get_booster().predict(
        xgb.DMatrix(features.loc[holdout_ids], enable_categorical=True),
        iteration_range=(0, model.best_iteration + 1),
    )
    labels = target.loc[holdout_ids]
    report = {
        "source_sha256": source_sha256,
        "xgboost": xgb.__version__, "device": device,
        "train_rows": len(train), "validation_rows": len(validation),
        "holdout_rows": len(holdout_ids), "features": features.shape[1],
        "best_iteration_zero_based": model.best_iteration,
        "validation_auc": model.best_score,
        "roc_auc": roc_auc_score(labels, predictions),
        "average_precision": average_precision_score(labels, predictions),
        "brier": brier_score_loss(labels, predictions),
        "elapsed_seconds": round(time.monotonic() - start, 2),
        "parameters": {**model.get_params(), "missing": "NaN"},
        "history_segment_holdout": evaluate_history_segments(
            history_flags(args.data, features.index), train, validation, holdout_ids,
            features, target, predictions, model,
        ),
        "feature_gain": model.get_booster().get_score(importance_type="gain"),
        "eda_top_missing": json.loads(eda.head(15).to_json(orient="records")),
        "eda_top_missing_rate_gaps": json.loads(
            eda.assign(rate_gap=lambda data: (
                data.default_rate_when_missing - data.default_rate_when_present
            ).abs()).loc[lambda data: data.missing_fraction.between(.01, .99)]
            .nlargest(12, "rate_gap").to_json(orient="records")
        ),
    }
    groups = {
        "external_scores": [name for name in features if name.startswith("EXT_SOURCE_")],
        "amounts": ["AMT_INCOME_TOTAL", "AMT_CREDIT", "AMT_ANNUITY", "AMT_GOODS_PRICE"],
        "bureau_inquiries": [name for name in features if name.startswith("AMT_REQ_CREDIT_BUREAU_")],
    }
    report["validation_ablations"] = {}
    for group, columns in groups.items():
        subset = features.drop(columns=columns)
        candidate = clone(model)
        candidate.fit(
            subset.loc[train], target.loc[train],
            eval_set=[(subset.loc[validation], target.loc[validation])], verbose=False,
        )
        report["validation_ablations"][group] = {
            "removed": columns,
            "validation_auc": candidate.best_score,
            "delta_auc": candidate.best_score - model.best_score,
        }

    # Same fit rows, validation rows, and permutations for both model families.
    raw = frame[features.columns]
    logistic = logistic_pipeline().fit(raw.loc[train], target.loc[train])
    sample = raw.loc[validation].sample(n=min(20000, len(validation)), random_state=42)
    sample_y = target.loc[sample.index]
    encoded = features.loc[sample.index]

    def boost_probability(table):
        return model.get_booster().predict(
            xgb.DMatrix(table, enable_categorical=True),
            iteration_range=(0, model.best_iteration + 1),
        )

    scorers = {
        "logistic": (sample, lambda table: logistic.predict_proba(table)[:, 1]),
        "xgboost": (encoded, boost_probability),
    }
    importance_groups = {
        **groups,
        **{name: [name] for name in [
            "EXT_SOURCE_2", "EXT_SOURCE_3", "EXT_SOURCE_1",
            "NAME_EDUCATION_TYPE", "FLAG_DOCUMENT_3", "DAYS_BIRTH",
            "DAYS_EMPLOYED", "AMT_GOODS_PRICE",
        ]},
    }
    permutations = [np.random.default_rng(seed).permutation(len(sample)) for seed in (42, 43, 44)]
    report["permutation_importance"] = {}
    for family, (table, score) in scorers.items():
        reference_auc = roc_auc_score(sample_y, score(table))
        drops = {}
        for group, columns in importance_groups.items():
            auc_drops = []
            for order in permutations:
                shuffled = table.copy()
                for name in columns:
                    shuffled[name] = table[name].array.take(order)
                auc_drops.append(reference_auc - roc_auc_score(sample_y, score(shuffled)))
            drops[group] = {"mean_auc_drop": float(np.mean(auc_drops)),
                            "sd_auc_drop": float(np.std(auc_drops, ddof=1))}
        report["permutation_importance"][family] = {
            "reference_auc": reference_auc, "validation_rows": len(sample), "groups": drops,
        }

    report["history_eda"] = profile_history(args.data, dev)
    args.output.write_text(json.dumps(report, indent=2, allow_nan=False) + "\n")


if __name__ == "__main__":
    main()
