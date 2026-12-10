"""Life-event style features derived from each applicant's own history (label-free).

The data has no absolute dates or places, so outside events (unemployment, inflation, holidays)
cannot be joined. What can be measured is *what changed shortly before the application*:
the onset of late payments, a jump in card use, a burst of new credit, loans closing, and
recent changes of phone, document or registration. Everything is relative to the application
day and uses only rows from before it.

    python build_events.py <data_dir> <protocol_dir>   # writes matrix_events.pkl
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd


def _div(a, b):
    return a.div(b.where(b.gt(0)))


def installment_events(data: Path) -> pd.DataFrame:
    p = pd.read_csv(data / "installments_payments.csv", usecols=[
        "SK_ID_CURR", "DAYS_INSTALMENT", "DAYS_ENTRY_PAYMENT", "AMT_INSTALMENT", "AMT_PAYMENT"])
    p = p.loc[p.DAYS_ENTRY_PAYMENT.lt(0) & p.DAYS_INSTALMENT.lt(0)].copy()
    p["late"] = p.DAYS_ENTRY_PAYMENT.gt(p.DAYS_INSTALMENT)
    p["short"] = p.AMT_PAYMENT.lt(p.AMT_INSTALMENT * 0.95)
    g = {}
    for label, lo, hi in (("90", -90, 0), ("90_to_365", -365, -90), ("365_plus", -4000, -365)):
        window = p.loc[p.DAYS_INSTALMENT.ge(lo) & p.DAYS_INSTALMENT.lt(hi if hi else 1)]
        agg = window.groupby("SK_ID_CURR").agg(n=("late", "size"), late=("late", "mean"), short=("short", "mean"))
        g[label] = agg
    late = p.loc[p.late].groupby("SK_ID_CURR").DAYS_INSTALMENT.agg(first="min", last="max", count="size")
    out = pd.DataFrame(index=p.SK_ID_CURR.unique())
    out["ev_inst_first_late_days_ago"] = -late["first"]
    out["ev_inst_last_late_days_ago"] = -late["last"]
    out["ev_inst_first_late_recent"] = late["first"].ge(-180).astype(float).where(late["first"].notna())
    out["ev_inst_late_rate_90"] = g["90"]["late"]
    out["ev_inst_late_rate_prior"] = g["90_to_365"]["late"]
    out["ev_inst_late_onset"] = g["90"]["late"] - g["365_plus"]["late"].reindex(g["90"].index)
    out["ev_inst_short_rate_90"] = g["90"]["short"]
    out["ev_inst_short_onset"] = g["90"]["short"] - g["365_plus"]["short"].reindex(g["90"].index)
    out["ev_inst_payments_90"] = g["90"]["n"]
    out["ev_inst_payments_drop"] = _div(g["90"]["n"], g["90_to_365"]["n"] / 3)  # recent pace vs the year before
    return out


def pos_card_events(data: Path) -> pd.DataFrame:
    out = []
    pos = pd.read_csv(data / "POS_CASH_balance.csv", usecols=["SK_ID_CURR", "MONTHS_BALANCE", "SK_DPD", "SK_DPD_DEF"])
    pos = pos.loc[pos.MONTHS_BALANCE.lt(0)]
    late = pos.loc[pos.SK_DPD.gt(0)].groupby("SK_ID_CURR").MONTHS_BALANCE.agg(first="min", last="max")
    ev = pd.DataFrame({"ev_pos_first_dpd_months_ago": -late["first"], "ev_pos_last_dpd_months_ago": -late["last"]})
    recent = pos.loc[pos.MONTHS_BALANCE.ge(-6)].groupby("SK_ID_CURR").agg(
        ev_pos_dpd_6m=("SK_DPD", "mean"), ev_pos_def_6m=("SK_DPD_DEF", "max"))
    older = pos.loc[pos.MONTHS_BALANCE.lt(-6)].groupby("SK_ID_CURR").SK_DPD.mean().rename("older")
    ev = ev.join(recent, how="outer").join(older, how="outer")
    ev["ev_pos_dpd_onset"] = ev.ev_pos_dpd_6m - ev.older
    out.append(ev.drop(columns="older"))

    c = pd.read_csv(data / "credit_card_balance.csv", usecols=[
        "SK_ID_CURR", "SK_ID_PREV", "MONTHS_BALANCE", "AMT_BALANCE", "AMT_CREDIT_LIMIT_ACTUAL",
        "AMT_PAYMENT_TOTAL_CURRENT", "AMT_INST_MIN_REGULARITY", "SK_DPD"])
    c = c.loc[c.MONTHS_BALANCE.lt(0)].sort_values(["SK_ID_CURR", "SK_ID_PREV", "MONTHS_BALANCE"])
    c["util"] = _div(c.AMT_BALANCE, c.AMT_CREDIT_LIMIT_ACTUAL).clip(0, 2)
    c["util_3m_ago"] = c.groupby(["SK_ID_CURR", "SK_ID_PREV"]).util.shift(3)
    c["jump"] = c.util - c.util_3m_ago
    c["min_only"] = c.AMT_PAYMENT_TOTAL_CURRENT.le(c.AMT_INST_MIN_REGULARITY * 1.05) & c.AMT_INST_MIN_REGULARITY.gt(0)
    recent = c.loc[c.MONTHS_BALANCE.ge(-12)]
    ev = recent.groupby("SK_ID_CURR").agg(
        ev_card_util_jump_max=("jump", "max"), ev_card_min_payment_share=("min_only", "mean"))
    last3 = c.loc[c.MONTHS_BALANCE.ge(-3)].groupby("SK_ID_CURR").util.mean()
    prior = c.loc[c.MONTHS_BALANCE.lt(-3) & c.MONTHS_BALANCE.ge(-12)].groupby("SK_ID_CURR").util.mean()
    ev["ev_card_util_trend"] = last3 - prior
    ev["ev_card_over_limit_share"] = recent.assign(o=recent.util.gt(1)).groupby("SK_ID_CURR").o.mean()
    out.append(ev)
    return pd.concat(out, axis=1)


def credit_events(data: Path) -> pd.DataFrame:
    b = pd.read_csv(data / "bureau.csv", usecols=[
        "SK_ID_CURR", "DAYS_CREDIT", "DAYS_CREDIT_ENDDATE", "DAYS_ENDDATE_FACT", "CREDIT_ACTIVE",
        "CNT_CREDIT_PROLONG", "AMT_CREDIT_SUM_OVERDUE", "CREDIT_DAY_OVERDUE"])
    b = b.loc[b.DAYS_CREDIT.lt(0)]
    agg = {}
    for d in (30, 90, 180):
        agg[f"ev_bureau_opened_{d}d"] = b.DAYS_CREDIT.ge(-d).groupby(b.SK_ID_CURR).sum()
    agg["ev_bureau_closed_90d"] = (b.DAYS_ENDDATE_FACT.ge(-90) & b.DAYS_ENDDATE_FACT.lt(0)).groupby(b.SK_ID_CURR).sum()
    agg["ev_bureau_active_past_end"] = (b.CREDIT_ACTIVE.eq("Active") & b.DAYS_CREDIT_ENDDATE.lt(0)).groupby(b.SK_ID_CURR).sum()
    agg["ev_bureau_prolonged"] = b.CNT_CREDIT_PROLONG.gt(0).groupby(b.SK_ID_CURR).sum()
    agg["ev_bureau_overdue_now"] = (b.AMT_CREDIT_SUM_OVERDUE.gt(0) | b.CREDIT_DAY_OVERDUE.gt(0)).groupby(b.SK_ID_CURR).sum()
    out = pd.DataFrame(agg)
    p = pd.read_csv(data / "previous_application.csv", usecols=["SK_ID_CURR", "DAYS_DECISION", "NAME_CONTRACT_STATUS"])
    p = p.loc[p.DAYS_DECISION.lt(0)]
    for d in (30, 90, 365):
        out = out.join(p.DAYS_DECISION.ge(-d).groupby(p.SK_ID_CURR).sum().rename(f"ev_prev_apps_{d}d"), how="outer")
    out = out.join(p.assign(r=p.NAME_CONTRACT_STATUS.eq("Refused") & p.DAYS_DECISION.ge(-90)).groupby("SK_ID_CURR").r.sum()
                   .rename("ev_prev_refused_90d"), how="outer")
    out = out.join(p.assign(c=p.NAME_CONTRACT_STATUS.isin(["Canceled", "Unused offer"]) & p.DAYS_DECISION.ge(-180))
                   .groupby("SK_ID_CURR").c.sum().rename("ev_prev_cancelled_180d"), how="outer")
    out["ev_credit_hunger"] = out.ev_bureau_opened_90d.fillna(0) + out.ev_prev_apps_90d.fillna(0)
    out["ev_hunger_vs_year"] = _div(out.ev_prev_apps_90d, out.ev_prev_apps_365d / 4)
    return out


def main(data_dir: str, protocol_dir: str) -> None:
    data, proto = Path(data_dir), Path(protocol_dir)
    d = pd.read_pickle(proto / "matrix.pkl")
    f = d["features"]
    ev = pd.concat([installment_events(data), pos_card_events(data), credit_events(data)], axis=1)
    f = f.join(ev, how="left", validate="one_to_one")
    # recent changes of phone, document and registration, and a new job
    f["ev_phone_changed_90d"] = f.DAYS_LAST_PHONE_CHANGE.ge(-90).astype(float).where(f.DAYS_LAST_PHONE_CHANGE.notna())
    f["ev_id_published_1y"] = f.DAYS_ID_PUBLISH.ge(-365).astype(float)
    f["ev_registration_1y"] = f.DAYS_REGISTRATION.ge(-365).astype(float)
    f["ev_new_job_1y"] = (f.DAYS_EMPLOYED.ge(-365) & f.DAYS_EMPLOYED.lt(0)).astype(float)
    ev_cols = [c for c in f.columns if c.startswith("ev_")]
    # last known delinquency from any source, in days
    f["ev_days_since_any_delinquency"] = pd.concat([
        f.ev_inst_last_late_days_ago, f.ev_pos_last_dpd_months_ago * 30], axis=1).min(axis=1)
    d["features"] = f
    d["event_columns"] = ev_cols + ["ev_days_since_any_delinquency"]
    pd.to_pickle(d, proto / "matrix_events.pkl")
    print("event features:", len(d["event_columns"]), "total:", f.shape[1], flush=True)


if __name__ == "__main__":
    main(*sys.argv[1:3])
