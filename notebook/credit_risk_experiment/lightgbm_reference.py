"""Fit a LightGBM reference on the same partitions as the XGBoost experiment."""

import argparse
import hashlib
import json
from pathlib import Path

import lightgbm as lgb
import numpy as np
import pandas as pd
from sklearn.metrics import average_precision_score, brier_score_loss, roc_auc_score
from sklearn.model_selection import train_test_split


def fit_xgboost(features, target, train, validation, depth, min_weight):
    from xgboost import XGBClassifier

    model = XGBClassifier(
        device="cuda", tree_method="hist", enable_categorical=True,
        eval_metric="auc", n_estimators=1800, learning_rate=0.035,
        max_depth=depth, min_child_weight=min_weight, reg_lambda=5,
        subsample=0.8, colsample_bytree=0.8, max_bin=256, n_jobs=6,
        random_state=42, early_stopping_rounds=70,
    )
    model.fit(
        features.loc[train], target.loc[train],
        eval_set=[(features.loc[validation], target.loc[validation])],
        verbose=False,
    )
    return model


def search_boosting(reference, features, target, train, validation):
    from sklearn.base import clone

    candidates = {"lightgbm_reference": reference}
    for depth, leaves, min_rows in ((7, 47, 75), (9, 63, 140)):
        candidate = clone(reference).set_params(
            max_depth=depth, num_leaves=leaves, min_child_samples=min_rows,
            learning_rate=0.035, n_estimators=2000, reg_lambda=5,
        )
        candidate.fit(
            features.loc[train], target.loc[train],
            eval_set=[(features.loc[validation], target.loc[validation])],
            callbacks=[lgb.early_stopping(70, verbose=False)],
        )
        candidates[f"lightgbm_depth_{depth}"] = candidate
    for depth, min_weight in ((5, 6), (7, 15)):
        candidates[f"xgboost_depth_{depth}"] = fit_xgboost(
            features, target, train, validation, depth, min_weight
        )
    predictions = {
        name: candidate.predict_proba(features.loc[validation])[:, 1]
        for name, candidate in candidates.items()
    }
    y = target.loc[validation]
    scores = {name: roc_auc_score(y, p) for name, p in predictions.items()}
    best_lgb = max((name for name in scores if name.startswith("lightgbm")), key=scores.get)
    best_xgb = max((name for name in scores if name.startswith("xgboost")), key=scores.get)
    ensembles = {
        "mean_all": list(candidates),
        "mean_best_families": [best_lgb, best_xgb],
    }
    for name, members in ensembles.items():
        scores[name] = roc_auc_score(y, np.mean([predictions[m] for m in members], axis=0))
    selected = max(scores, key=scores.get)
    members = ensembles.get(selected, [selected])
    return [candidates[m] for m in members], {
        "scores": scores, "selected": selected, "members": members,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("data", "holdout", "output"):
        parser.add_argument(name, type=Path)
    parser.add_argument("--history", action="store_true")
    parser.add_argument("--windows", action="store_true")
    parser.add_argument("--evaluate-holdout", action="store_true")
    parser.add_argument("--model-search", action="store_true")
    parser.add_argument("--behavior", action="store_true")
    parser.add_argument("--catboost-reference", action="store_true")
    parser.add_argument("--xgboost-reference", action="store_true")
    parser.add_argument("--numeric-bureau-rates", action="store_true")
    parser.add_argument("--peer-target-rates", action="store_true")
    parser.add_argument("--refit-development", action="store_true")
    parser.add_argument("--feature-diagnostics", action="store_true")
    parser.add_argument("--fold-ensemble", action="store_true")
    parser.add_argument("--credit-capacity", action="store_true")
    parser.add_argument("--loan-sequences", action="store_true")
    args = parser.parse_args()
    if args.loan_sequences and not args.behavior:
        parser.error("--loan-sequences requires --behavior")
    if args.credit_capacity and not (args.behavior and args.numeric_bureau_rates):
        parser.error("--credit-capacity requires --behavior and --numeric-bureau-rates")
    if args.fold_ensemble and not args.behavior:
        parser.error("--fold-ensemble requires --behavior")
    if args.feature_diagnostics and not (
        args.behavior and args.xgboost_reference and not args.evaluate_holdout and not args.peer_target_rates
    ):
        parser.error("Diagnostics require --behavior --xgboost-reference and development-only evaluation")
    if args.peer_target_rates and not args.behavior:
        parser.error("--peer-target-rates requires --behavior")
    if args.refit_development and not (args.xgboost_reference and args.evaluate_holdout):
        parser.error("--refit-development requires --xgboost-reference and --evaluate-holdout")
    if args.numeric_bureau_rates and not args.windows:
        parser.error("--numeric-bureau-rates requires --windows")
    if sum((args.catboost_reference, args.xgboost_reference, args.model_search)) > 1:
        parser.error("Choose one model selection mode")
    if args.behavior and not args.windows:
        parser.error("--behavior requires --windows")
    if args.windows and not args.history:
        parser.error("--windows requires --history")
    with args.data.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    frame = pd.read_csv(args.data).set_index("SK_ID_CURR", verify_integrity=True)
    target = frame.pop("TARGET")
    features = frame.drop(columns="CODE_GENDER")
    if args.history:
        from history_features import history_features

        features["annuity_to_income"] = features.AMT_ANNUITY.div(
            features.AMT_INCOME_TOTAL.where(features.AMT_INCOME_TOTAL.gt(0)))
        features["credit_to_goods"] = features.AMT_CREDIT.div(
            features.AMT_GOODS_PRICE.where(features.AMT_GOODS_PRICE.gt(0)))
        features = features.join(history_features(args.data.parent), validate="one_to_one")
    if args.windows:
        from history_windows import history_windows

        window_features = history_windows(args.data.parent)
        if args.numeric_bureau_rates:
            rates = window_features.filter(regex=r"^bureau_balance_.*account_late_rate$")
            window_features[rates.columns] = rates.astype("float64")
        features = features.join(window_features, validate="one_to_one")
        external = features[["EXT_SOURCE_1", "EXT_SOURCE_2", "EXT_SOURCE_3"]]
        features["external_mean"] = external.mean(axis=1)
        features["external_min"] = external.min(axis=1)
        features["external_std"] = external.std(axis=1)
        features["external_observed"] = external.count(axis=1)
        features["employment_to_age"] = features.DAYS_EMPLOYED.where(
            features.DAYS_EMPLOYED.lt(0)).div(features.DAYS_BIRTH)
        features["credit_to_annuity"] = features.AMT_CREDIT.div(
            features.AMT_ANNUITY.where(features.AMT_ANNUITY.gt(0)))
    holdout = pd.read_csv(args.holdout)["SK_ID_CURR"]
    dev = features.index[~features.index.isin(holdout)]
    train, validation = train_test_split(
        dev, test_size=0.2, random_state=42, stratify=target.loc[dev]
    )
    if args.behavior:
        from behavior_features import add_peer_ratios, installment_windows

        installments = installment_windows(args.data.parent, sequences=args.loan_sequences)
        features = features.join(installments, validate="one_to_one")
        if args.loan_sequences:
            from loan_sequences import credit_card_sequences

            features = features.join(credit_card_sequences(args.data.parent), validate="one_to_one")
        if args.credit_capacity:
            from credit_capacity import add_credit_capacity

            add_credit_capacity(features)
        if args.fold_ensemble:
            from fold_ensemble import evaluate_folds

            report = evaluate_folds(features, target, dev, holdout, fit_xgboost)
            report.update(source_sha256=digest, evaluation_split="holdout")
            args.output.write_text(json.dumps(report, indent=2) + "\n")
            return
        add_peer_ratios(features, train)
    for name in features.select_dtypes(include="object"):
        levels = pd.Index(features.loc[train, name].dropna().unique()).sort_values()
        features[name] = pd.Categorical(features[name], categories=levels)
    if args.peer_target_rates:
        from behavior_features import add_peer_target_rates

        features = add_peer_target_rates(features, target, train, validation)
    if args.catboost_reference:
        from catboost import CatBoostClassifier

        categories = list(features.select_dtypes(include="category"))
        for column in categories:
            features[column] = features[column].astype("string").fillna("__missing__").astype("object")
        model = CatBoostClassifier(
            task_type="GPU", devices="0", loss_function="Logloss", eval_metric="AUC",
            iterations=1800, depth=6, learning_rate=0.04, l2_leaf_reg=6,
            cat_features=categories, random_seed=42, early_stopping_rounds=80,
            verbose=False, allow_writing_files=False,
        )
        model.fit(features.loc[train], target.loc[train],
                  eval_set=(features.loc[validation], target.loc[validation]))
        best_iteration = model.get_best_iteration() + 1
        validation_auc = model.get_best_score()["validation"]["AUC"]
    elif args.xgboost_reference:
        model = fit_xgboost(features, target, train, validation, depth=5, min_weight=6)
        best_iteration = model.best_iteration + 1
        validation_auc = model.best_score
    else:
        model = lgb.LGBMClassifier(
            objective="binary", metric="auc", n_estimators=1500, learning_rate=0.05,
            num_leaves=31, max_depth=5, min_child_samples=20, subsample=0.8,
            subsample_freq=1, colsample_bytree=0.8, reg_lambda=1.0,
            random_state=42, n_jobs=8, verbosity=-1,
        )
        model.fit(features.loc[train], target.loc[train],
                  eval_set=[(features.loc[validation], target.loc[validation])],
                  callbacks=[lgb.early_stopping(50, verbose=False)])
        best_iteration = model.best_iteration_
        validation_auc = model.best_score_["valid_0"]["auc"]
    use_validation = args.history and not args.evaluate_holdout
    evaluation = validation if use_validation else holdout
    search = None
    if args.model_search:
        selected, search = search_boosting(model, features, target, train, validation)
    else:
        selected = [model]
    if args.refit_development:
        from sklearn.base import clone

        if args.peer_target_rates:
            base_features = features.drop(columns=features.filter(regex="^oof_rate_").columns)
            features = add_peer_target_rates(base_features, target, dev, holdout)
        refit = clone(model).set_params(n_estimators=best_iteration, early_stopping_rounds=None)
        refit.fit(features.loc[dev], target.loc[dev], verbose=False)
        selected = [refit]
    elif args.peer_target_rates and not use_validation:
        parser.error("Holdout with --peer-target-rates requires --refit-development")
    p = np.mean([candidate.predict_proba(features.loc[evaluation])[:, 1]
                 for candidate in selected], axis=0)
    y = target.loc[evaluation]
    report = dict(source_sha256=digest, version=lgb.__version__,
                  train_rows=len(train), validation_rows=len(validation), holdout_rows=len(holdout),
                  best_iteration=best_iteration, validation_auc=validation_auc,
                  roc_auc=roc_auc_score(y, p), average_precision=average_precision_score(y, p),
                  brier=brier_score_loss(y, p), parameters=model.get_params())
    if args.catboost_reference or args.xgboost_reference:
        from importlib.metadata import version

        family = "catboost" if args.catboost_reference else "xgboost"
        report.update(model_family=family, version=version(family))
        if family == "xgboost":
            report["parameters"]["missing"] = "NaN"
    if args.history:
        report.update(features=features.shape[1], evaluation_split="validation" if use_validation else "holdout")
    if args.refit_development:
        report.update(final_fit_rows=len(dev), final_fit_parameters={
            **selected[0].get_params(), "missing": "NaN",
        })
    if search:
        report.update(model_search=search, validation_auc=search["scores"][search["selected"]])
    if args.feature_diagnostics:
        from feature_diagnostics import feature_ablations, feature_profile, logistic_influence

        report["diagnostics"] = {
            "profile": feature_profile(features.loc[train], target.loc[train]),
            "influence": logistic_influence(
                features.loc[train], features.loc[validation], target.loc[train], target.loc[validation],
            ),
            "ablations": feature_ablations(features, target, train, validation, fit_xgboost, model),
        }
    args.output.write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    main()
