"""Record-level stacking: score every previous loan and every bureau credit, then aggregate per applicant.

Each record carries the target of its applicant, a model learns "what does this record say about
default", and the per-applicant mean, max, min, std and latest record score become features.
Two top solutions reported about +0.003 AUC from this.

Leak control (the whole point of the module):
- records of the *training* applicants get **out-of-fold** scores: an inner group split by applicant,
  so a record is never scored by a model that saw its own applicant's label;
- records of the applicants being scored (validation fold, sealed set, test) are scored by a model
  fitted on the training applicants only;
- record models use fixed tree counts (no early stopping on labels) and record-only columns, and
  columns that describe the future of the old loan (termination, last due, first drawing) are not used.

    python cv_stack.py <protocol_dir> <name>      # outer CV on dev
"""

from __future__ import annotations

import numpy as np
import pandas as pd

PREV_COLS = [
    "SK_ID_CURR", "NAME_CONTRACT_TYPE", "AMT_ANNUITY", "AMT_APPLICATION", "AMT_CREDIT", "AMT_DOWN_PAYMENT",
    "AMT_GOODS_PRICE", "WEEKDAY_APPR_PROCESS_START", "HOUR_APPR_PROCESS_START", "RATE_DOWN_PAYMENT",
    "NAME_CASH_LOAN_PURPOSE", "NAME_CONTRACT_STATUS", "DAYS_DECISION", "NAME_PAYMENT_TYPE", "CODE_REJECT_REASON",
    "NAME_TYPE_SUITE", "NAME_CLIENT_TYPE", "NAME_GOODS_CATEGORY", "NAME_PORTFOLIO", "NAME_PRODUCT_TYPE",
    "CHANNEL_TYPE", "SELLERPLACE_AREA", "NAME_SELLER_INDUSTRY", "CNT_PAYMENT", "NAME_YIELD_GROUP",
    "PRODUCT_COMBINATION", "NFLAG_INSURED_ON_APPROVAL",
]
BUREAU_COLS = [
    "SK_ID_CURR", "SK_ID_BUREAU", "CREDIT_ACTIVE", "CREDIT_CURRENCY", "DAYS_CREDIT", "CREDIT_DAY_OVERDUE",
    "DAYS_CREDIT_ENDDATE", "DAYS_ENDDATE_FACT", "AMT_CREDIT_MAX_OVERDUE", "CNT_CREDIT_PROLONG", "AMT_CREDIT_SUM",
    "AMT_CREDIT_SUM_DEBT", "AMT_CREDIT_SUM_LIMIT", "AMT_CREDIT_SUM_OVERDUE", "CREDIT_TYPE", "DAYS_CREDIT_UPDATE",
    "AMT_ANNUITY",
]


def _ratio(a, b):
    return a.div(b.where(b.gt(0)))


def load_previous(data) -> tuple[pd.DataFrame, list[str], str]:
    p = pd.read_csv(data / "previous_application.csv", usecols=PREV_COLS)
    p = p.loc[p.DAYS_DECISION.lt(0)].reset_index(drop=True)
    p["credit_to_goods"] = _ratio(p.AMT_CREDIT, p.AMT_GOODS_PRICE)
    p["credit_to_application"] = _ratio(p.AMT_CREDIT, p.AMT_APPLICATION)
    p["rate_proxy"] = (p.AMT_ANNUITY * p.CNT_PAYMENT / p.AMT_CREDIT.where(p.AMT_CREDIT.gt(0)) - 1).clip(0, 2)
    for c in p.select_dtypes("object"):
        p[c] = p[c].astype("category")
    return p, [c for c in p.columns if c != "SK_ID_CURR"], "DAYS_DECISION"


def load_bureau(data) -> tuple[pd.DataFrame, list[str], str]:
    b = pd.read_csv(data / "bureau.csv", usecols=BUREAU_COLS)
    b = b.loc[b.DAYS_CREDIT.lt(0)].reset_index(drop=True)
    bb = pd.read_csv(data / "bureau_balance.csv")
    bb = bb.loc[bb.MONTHS_BALANCE.lt(0)]
    counts = bb.groupby(["SK_ID_BUREAU", "STATUS"]).size().unstack(fill_value=0)
    total = counts.sum(axis=1)
    shares = counts.div(total, axis=0).add_prefix("bb_share_")
    recent = bb.loc[bb.MONTHS_BALANCE.ge(-6)].groupby(["SK_ID_BUREAU", "STATUS"]).size().unstack(fill_value=0)
    recent_late = recent.reindex(columns=["1", "2", "3", "4", "5"], fill_value=0).sum(axis=1) / recent.sum(axis=1)
    summary = shares.assign(bb_months=total, bb_recent_late_share=recent_late)
    b = b.join(summary, on="SK_ID_BUREAU")
    for c in b.select_dtypes("object"):
        b[c] = b[c].astype("category")
    return b.drop(columns="SK_ID_BUREAU"), [c for c in b.columns if c not in ("SK_ID_CURR", "SK_ID_BUREAU")], "DAYS_CREDIT"


def _fit_predict(frame, cols, y, fit_mask, pred_mask, seed):
    from xgboost import XGBClassifier

    model = XGBClassifier(device="cuda", tree_method="hist", enable_categorical=True, n_estimators=300,
                          learning_rate=0.08, max_depth=5, min_child_weight=20, subsample=0.8, colsample_bytree=0.8,
                          reg_lambda=5, max_bin=128, n_jobs=6, random_state=seed)
    model.fit(frame.loc[fit_mask, cols], y[fit_mask])
    return model.predict_proba(frame.loc[pred_mask, cols])[:, 1]


def stack_aggregates(rec: pd.DataFrame, cols: list[str], order: str, name: str, target: pd.Series,
                     train_ids: np.ndarray, apply_ids: np.ndarray, seed: int = 0, inner: int = 5) -> pd.DataFrame:
    """Per-applicant aggregates of record scores for ``train_ids`` (out of fold) and ``apply_ids``."""
    app = rec["SK_ID_CURR"].to_numpy()
    y = target.reindex(app).to_numpy()  # NaN for applicants whose label we must not use
    in_train, in_apply = np.isin(app, train_ids), np.isin(app, apply_ids)
    assert not (in_train & in_apply).any(), "an applicant is both a training and a scored applicant"
    labelled = np.nan_to_num(y, nan=0).astype(int)
    score = np.full(len(rec), np.nan)
    rng = np.random.default_rng(seed)
    for chunk in np.array_split(rng.permutation(train_ids), inner):
        held = np.isin(app, chunk)
        score[held] = _fit_predict(rec, cols, labelled, in_train & ~held, held, seed)
    score[in_apply] = _fit_predict(rec, cols, labelled, in_train, in_apply, seed)
    keep = in_train | in_apply
    s = pd.DataFrame({"SK_ID_CURR": app[keep], "s": score[keep], "o": rec[order].to_numpy()[keep]})
    g = s.groupby("SK_ID_CURR").s
    out = pd.DataFrame({f"stk_{name}_mean": g.mean(), f"stk_{name}_max": g.max(), f"stk_{name}_min": g.min(),
                        f"stk_{name}_std": g.std()})
    out[f"stk_{name}_last"] = s.sort_values("o").drop_duplicates("SK_ID_CURR", keep="last").set_index("SK_ID_CURR").s
    return out


def _finish(frame: pd.DataFrame, order: str) -> tuple[pd.DataFrame, list[str], str]:
    frame = frame.reset_index().drop(columns="SK_ID_PREV")
    return frame, [c for c in frame.columns if c not in ("SK_ID_CURR", order)] + [order], order


def load_pos(data):
    """One record per earlier POS/cash loan: how it was repaid before the application."""
    p = pd.read_csv(data / "POS_CASH_balance.csv", usecols=[
        "SK_ID_PREV", "SK_ID_CURR", "MONTHS_BALANCE", "CNT_INSTALMENT", "CNT_INSTALMENT_FUTURE", "NAME_CONTRACT_STATUS",
        "SK_DPD", "SK_DPD_DEF"])
    p = p.loc[p.MONTHS_BALANCE.lt(0)].sort_values("MONTHS_BALANCE")
    g = p.groupby(["SK_ID_CURR", "SK_ID_PREV"])
    out = g.agg(pos_months=("MONTHS_BALANCE", "size"), pos_last_month=("MONTHS_BALANCE", "max"),
                pos_first_month=("MONTHS_BALANCE", "min"), pos_dpd_max=("SK_DPD", "max"),
                pos_dpd_def_max=("SK_DPD_DEF", "max"), pos_late_share=("SK_DPD", lambda s: (s > 0).mean()),
                pos_term=("CNT_INSTALMENT", "max"), pos_left=("CNT_INSTALMENT_FUTURE", "last"))
    out["pos_status"] = g.NAME_CONTRACT_STATUS.last().astype("category")
    return _finish(out, "pos_last_month")


def load_installments(data):
    """One record per earlier loan: lateness and shortfall of its observed instalments."""
    p = pd.read_csv(data / "installments_payments.csv", usecols=[
        "SK_ID_PREV", "SK_ID_CURR", "DAYS_INSTALMENT", "DAYS_ENTRY_PAYMENT", "AMT_INSTALMENT", "AMT_PAYMENT"])
    p = p.loc[p.DAYS_ENTRY_PAYMENT.lt(0) & p.DAYS_INSTALMENT.lt(0)].copy()
    p["delay"] = (p.DAYS_ENTRY_PAYMENT - p.DAYS_INSTALMENT).clip(lower=0)
    p["late"] = p.delay.gt(0).astype("float32")
    p["short"] = ((p.AMT_INSTALMENT - p.AMT_PAYMENT).clip(lower=0) / p.AMT_INSTALMENT.where(p.AMT_INSTALMENT.gt(0)))
    out = p.groupby(["SK_ID_CURR", "SK_ID_PREV"]).agg(
        inst_n=("delay", "size"), inst_delay_mean=("delay", "mean"), inst_delay_max=("delay", "max"),
        inst_late_share=("late", "mean"), inst_short_mean=("short", "mean"), inst_amount_mean=("AMT_INSTALMENT", "mean"),
        inst_last_due=("DAYS_INSTALMENT", "max"), inst_first_due=("DAYS_INSTALMENT", "min"))
    return _finish(out, "inst_last_due")


def load_cards(data):
    """One record per earlier credit card account."""
    c = pd.read_csv(data / "credit_card_balance.csv", usecols=[
        "SK_ID_PREV", "SK_ID_CURR", "MONTHS_BALANCE", "AMT_BALANCE", "AMT_CREDIT_LIMIT_ACTUAL", "SK_DPD",
        "CNT_DRAWINGS_CURRENT", "AMT_PAYMENT_TOTAL_CURRENT", "AMT_INST_MIN_REGULARITY"])
    c = c.loc[c.MONTHS_BALANCE.lt(0)].sort_values("MONTHS_BALANCE")
    c["util"] = _ratio(c.AMT_BALANCE, c.AMT_CREDIT_LIMIT_ACTUAL).clip(0, 2)
    c["min_only"] = (c.AMT_PAYMENT_TOTAL_CURRENT.le(c.AMT_INST_MIN_REGULARITY * 1.05) & c.AMT_INST_MIN_REGULARITY.gt(0)).astype("float32")
    g = c.groupby(["SK_ID_CURR", "SK_ID_PREV"])
    out = g.agg(card_months=("MONTHS_BALANCE", "size"), card_last_month=("MONTHS_BALANCE", "max"),
                card_util_mean=("util", "mean"), card_util_max=("util", "max"), card_util_last=("util", "last"),
                card_dpd_max=("SK_DPD", "max"), card_draw_sum=("CNT_DRAWINGS_CURRENT", "sum"),
                card_limit_last=("AMT_CREDIT_LIMIT_ACTUAL", "last"), card_min_only=("min_only", "mean"))
    return _finish(out, "card_last_month")
