"""Evaluate credit-score probabilities by observed prior consumer-loan count."""

import numpy as np
import pandas as pd
from sklearn.metrics import average_precision_score, brier_score_loss, roc_auc_score


def evaluate_purchase_history(data_dir, labels, probabilities):
    applications = pd.read_csv(
        data_dir / "previous_application.csv",
        usecols=["SK_ID_CURR", "SK_ID_PREV", "DAYS_DECISION",
                 "NAME_CONTRACT_STATUS", "NAME_CONTRACT_TYPE"],
    )
    eligible = applications.loc[
        applications["SK_ID_CURR"].isin(labels.index)
        & applications["DAYS_DECISION"].lt(0)
        & applications["NAME_CONTRACT_STATUS"].eq("Approved")
        & applications["NAME_CONTRACT_TYPE"].eq("Consumer loans"),
        ["SK_ID_CURR", "SK_ID_PREV"],
    ].drop_duplicates()
    pos = pd.read_csv(
        data_dir / "POS_CASH_balance.csv", usecols=["SK_ID_PREV", "MONTHS_BALANCE"]
    )
    prior_pos = pos.loc[pos["MONTHS_BALANCE"].lt(0), "SK_ID_PREV"]
    confirmed = eligible.loc[eligible["SK_ID_PREV"].isin(prior_pos)]
    counts = eligible.groupby("SK_ID_CURR")["SK_ID_PREV"].nunique().reindex(labels.index, fill_value=0)
    segment_masks = {"zero_observed": counts.eq(0), "one": counts.eq(1), "two_or_more": counts.ge(2)}
    scores = {}
    for name, mask in segment_masks.items():
        y, p = labels.loc[mask], np.asarray(probabilities)[mask.to_numpy()]
        scores[name] = {
            "rows": len(y), "positives": int(y.sum()), "default_rate": float(y.mean()),
            "mean_prediction": float(p.mean()), "roc_auc": roc_auc_score(y, p),
            "average_precision": average_precision_score(y, p), "brier": brier_score_loss(y, p),
        }
    return {
        "distinct_eligible_loans": int(eligible["SK_ID_PREV"].nunique()),
        "loans_with_prior_pos_snapshot": int(confirmed["SK_ID_PREV"].nunique()),
        "scores": scores,
    }
