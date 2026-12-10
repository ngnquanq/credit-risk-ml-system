"""Build the label-free feature matrix once: Codex's builders plus features from published solutions.

Nothing here reads TARGET, so it is safe to cache and reuse in every CV fold:
- ``base``: the 253-feature set the earlier session ended on (application + history + windows +
  installment windows + peer ratios fitted on dev rows only), CODE_GENDER already dropped;
- ``new_*``: previous-application interest rate and term, time-decayed repayment aggregates,
  EXT_SOURCE interactions, per-person ratios.

All history rows are restricted to events before the application (DAYS_* < 0, MONTHS_BALANCE < 0).

    python build_matrix.py <data_dir> <codex_dir> <protocol_dir>
"""

from __future__ import annotations

import sys
from pathlib import Path

import numpy as np
import pandas as pd


def _div(a, b):
    return a.div(b.where(b.gt(0)))


def previous_application_rate(data: Path) -> pd.DataFrame:
    """Interest-rate and term proxies from earlier loans (total repayment / credit - 1)."""
    p = pd.read_csv(data / "previous_application.csv", usecols=[
        "SK_ID_CURR", "DAYS_DECISION", "NAME_CONTRACT_STATUS", "AMT_ANNUITY", "AMT_CREDIT", "AMT_APPLICATION",
        "AMT_DOWN_PAYMENT", "AMT_GOODS_PRICE", "CNT_PAYMENT", "NAME_YIELD_GROUP"])
    p = p.loc[p.DAYS_DECISION.lt(0)].copy()
    ok = p.NAME_CONTRACT_STATUS.eq("Approved") & p.CNT_PAYMENT.gt(0) & p.AMT_ANNUITY.gt(0) & p.AMT_CREDIT.gt(0)
    p["rate"] = (p.AMT_ANNUITY * p.CNT_PAYMENT / p.AMT_CREDIT - 1).where(ok).clip(0, 2)
    p["term"] = p.CNT_PAYMENT.where(ok)
    p["down_ratio"] = _div(p.AMT_DOWN_PAYMENT.fillna(0), p.AMT_GOODS_PRICE)
    p["credit_to_goods"] = _div(p.AMT_CREDIT, p.AMT_GOODS_PRICE)
    p["recent_rate"] = p.rate.where(p.DAYS_DECISION.ge(-365))
    p["high_yield"] = p.NAME_YIELD_GROUP.eq("high").where(p.NAME_YIELD_GROUP.ne("XNA"))
    latest = p.sort_values("DAYS_DECISION").drop_duplicates("SK_ID_CURR", keep="last").set_index("SK_ID_CURR")
    out = p.groupby("SK_ID_CURR").agg(
        new_prev_rate_mean=("rate", "mean"), new_prev_rate_max=("rate", "max"), new_prev_rate_min=("rate", "min"),
        new_prev_recent_rate_mean=("recent_rate", "mean"), new_prev_term_mean=("term", "mean"),
        new_prev_down_ratio_mean=("down_ratio", "mean"), new_prev_credit_to_goods_mean=("credit_to_goods", "mean"),
        new_prev_high_yield_share=("high_yield", "mean"),
    )
    out["new_prev_latest_rate"] = latest["rate"]
    out["new_prev_latest_term"] = latest["term"]
    return out


def decayed_repayment(data: Path) -> pd.DataFrame:
    """Time-weighted means: recent events count more (tau in days for instalments, months for POS/cards)."""
    out = []
    pay = pd.read_csv(data / "installments_payments.csv", usecols=[
        "SK_ID_CURR", "DAYS_INSTALMENT", "DAYS_ENTRY_PAYMENT", "AMT_INSTALMENT", "AMT_PAYMENT"])
    pay = pay.loc[pay.DAYS_ENTRY_PAYMENT.lt(0) & pay.DAYS_INSTALMENT.lt(0)].copy()
    pay["delay"] = (pay.DAYS_ENTRY_PAYMENT - pay.DAYS_INSTALMENT).clip(lower=0)
    pay["late"] = pay.delay.gt(0).astype(float)
    pay["short"] = _div((pay.AMT_INSTALMENT - pay.AMT_PAYMENT).clip(lower=0), pay.AMT_INSTALMENT).fillna(0)
    for tau in (180, 730):
        w = np.exp(pay.DAYS_INSTALMENT / tau)
        grouped = pd.DataFrame({"w": w, "wd": w * pay.delay, "wl": w * pay.late, "ws": w * pay.short,
                                "SK_ID_CURR": pay.SK_ID_CURR}).groupby("SK_ID_CURR").sum()
        out.append(pd.DataFrame({
            f"new_inst_decay{tau}_delay": grouped.wd / grouped.w,
            f"new_inst_decay{tau}_late": grouped.wl / grouped.w,
            f"new_inst_decay{tau}_short": grouped.ws / grouped.w,
            f"new_inst_decay{tau}_weight": grouped.w,
        }))
    pos = pd.read_csv(data / "POS_CASH_balance.csv", usecols=["SK_ID_CURR", "MONTHS_BALANCE", "SK_DPD"])
    pos = pos.loc[pos.MONTHS_BALANCE.lt(0)]
    for tau in (6, 24):
        w = np.exp(pos.MONTHS_BALANCE / tau)
        g = pd.DataFrame({"w": w, "wd": w * pos.SK_DPD.clip(upper=365), "wl": w * pos.SK_DPD.gt(0),
                          "SK_ID_CURR": pos.SK_ID_CURR}).groupby("SK_ID_CURR").sum()
        out.append(pd.DataFrame({f"new_pos_decay{tau}_dpd": g.wd / g.w, f"new_pos_decay{tau}_late": g.wl / g.w}))
    cards = pd.read_csv(data / "credit_card_balance.csv", usecols=[
        "SK_ID_CURR", "MONTHS_BALANCE", "AMT_BALANCE", "AMT_CREDIT_LIMIT_ACTUAL", "SK_DPD"])
    cards = cards.loc[cards.MONTHS_BALANCE.lt(0)].copy()
    cards["util"] = _div(cards.AMT_BALANCE, cards.AMT_CREDIT_LIMIT_ACTUAL).clip(0, 2)
    cards = cards.dropna(subset=["util"])
    for tau in (6, 24):
        w = np.exp(cards.MONTHS_BALANCE / tau)
        g = pd.DataFrame({"w": w, "wu": w * cards.util, "wd": w * cards.SK_DPD.clip(upper=365),
                          "SK_ID_CURR": cards.SK_ID_CURR}).groupby("SK_ID_CURR").sum()
        out.append(pd.DataFrame({f"new_card_decay{tau}_util": g.wu / g.w, f"new_card_decay{tau}_dpd": g.wd / g.w}))
    return pd.concat(out, axis=1)


def application_extras(f: pd.DataFrame) -> pd.DataFrame:
    e = f[["EXT_SOURCE_1", "EXT_SOURCE_2", "EXT_SOURCE_3"]]
    x = pd.DataFrame(index=f.index)
    x["new_ext_prod"] = e.prod(axis=1, skipna=True).where(e.count(axis=1).gt(0))
    x["new_ext23_prod"] = (e.EXT_SOURCE_2 * e.EXT_SOURCE_3)
    weights = pd.Series({"EXT_SOURCE_1": 2.0, "EXT_SOURCE_2": 3.0, "EXT_SOURCE_3": 4.0})
    x["new_ext_weighted"] = (e * weights).sum(axis=1, min_count=1) / e.notna().mul(weights).sum(axis=1).replace(0, np.nan)
    x["new_ext_range"] = e.max(axis=1) - e.min(axis=1)
    age = (-f.DAYS_BIRTH) / 365.25
    x["new_age_years"] = age
    x["new_ext_mean_x_age"] = e.mean(axis=1) * age
    x["new_ext_mean_x_credit_term"] = e.mean(axis=1) * _div(f.AMT_CREDIT, f.AMT_ANNUITY)
    x["new_income_per_person"] = _div(f.AMT_INCOME_TOTAL, f.CNT_FAM_MEMBERS)
    x["new_credit_per_person"] = _div(f.AMT_CREDIT, f.CNT_FAM_MEMBERS)
    x["new_phone_change_to_age"] = f.DAYS_LAST_PHONE_CHANGE / f.DAYS_BIRTH
    x["new_registration_to_age"] = f.DAYS_REGISTRATION / f.DAYS_BIRTH
    x["new_id_publish_to_age"] = f.DAYS_ID_PUBLISH / f.DAYS_BIRTH
    x["new_goods_to_income"] = _div(f.AMT_GOODS_PRICE, f.AMT_INCOME_TOTAL)
    x["new_credit_minus_goods"] = f.AMT_CREDIT - f.AMT_GOODS_PRICE
    return x


def main(data_dir: str, codex_dir: str, protocol_dir: str) -> None:
    data, codex, proto = Path(data_dir), Path(codex_dir), Path(protocol_dir)
    sys.path[:0] = [str(codex), str(proto)]
    import protocol as P
    from behavior_features import add_peer_ratios, installment_windows
    from history_features import history_features
    from history_windows import history_windows

    frame = pd.read_csv(data / "application_train.csv").set_index("SK_ID_CURR", verify_integrity=True)
    target = frame.pop("TARGET")
    features = frame.drop(columns="CODE_GENDER")  # gender is never a model input (ADR-0013, E6)
    ids = pd.DataFrame({"SK_ID_CURR": features.index, "TARGET": target.to_numpy()})
    old = pd.read_csv(codex / "holdout_ids.csv")["SK_ID_CURR"]
    dev_pos, sealed_pos = P.split_ids(ids, old, proto)
    dev, sealed = features.index[dev_pos], features.index[sealed_pos]

    features["annuity_to_income"] = _div(features.AMT_ANNUITY, features.AMT_INCOME_TOTAL)
    features["credit_to_goods"] = _div(features.AMT_CREDIT, features.AMT_GOODS_PRICE)
    features = features.join(history_features(data), validate="one_to_one")
    features = features.join(history_windows(data), validate="one_to_one")
    ext = features[["EXT_SOURCE_1", "EXT_SOURCE_2", "EXT_SOURCE_3"]]
    features["external_mean"], features["external_min"] = ext.mean(axis=1), ext.min(axis=1)
    features["external_std"], features["external_observed"] = ext.std(axis=1), ext.count(axis=1)
    features["employment_to_age"] = features.DAYS_EMPLOYED.where(features.DAYS_EMPLOYED.lt(0)).div(features.DAYS_BIRTH)
    features["credit_to_annuity"] = _div(features.AMT_CREDIT, features.AMT_ANNUITY)
    features = features.join(installment_windows(data), validate="one_to_one")
    add_peer_ratios(features, dev)  # label-free medians, fitted on dev rows only
    base_columns = list(features.columns)
    print("base features:", len(base_columns), flush=True)

    new = pd.concat([application_extras(features), previous_application_rate(data), decayed_repayment(data)], axis=1)
    features = features.join(new, how="left", validate="one_to_one")
    print("new features:", features.shape[1] - len(base_columns), flush=True)

    for name in features.select_dtypes(include="object"):
        features[name] = features[name].astype("category")
    out = {"features": features, "target": target, "dev": dev, "sealed": sealed, "base_columns": base_columns,
           "features_hash": P.features_hash(features.columns)}
    pd.to_pickle(out, proto / "matrix.pkl")
    print("saved", features.shape, "dev", len(dev), "sealed", len(sealed), "hash", out["features_hash"], flush=True)


if __name__ == "__main__":
    main(*sys.argv[1:4])
