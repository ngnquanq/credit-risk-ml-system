"""Recency, trend and account mix features observed before application."""

import pandas as pd


def history_windows(data):
    bureau = pd.read_csv(data / "bureau.csv", usecols=[
        "SK_ID_CURR", "SK_ID_BUREAU", "DAYS_CREDIT", "DAYS_CREDIT_UPDATE",
        "DAYS_CREDIT_ENDDATE", "CREDIT_ACTIVE", "CREDIT_TYPE",
        "AMT_CREDIT_SUM", "AMT_CREDIT_SUM_DEBT",
    ])
    bureau = bureau.loc[bureau.DAYS_CREDIT.lt(0) & bureau.DAYS_CREDIT_UPDATE.lt(0)]
    balance = pd.read_csv(data / "bureau_balance.csv", dtype={"STATUS": "category"})
    balance = balance.loc[balance.MONTHS_BALANCE.lt(0)].merge(
        bureau[["SK_ID_CURR", "SK_ID_BUREAU"]], on="SK_ID_BUREAU", validate="many_to_one"
    )
    balance["dpd_class"] = pd.to_numeric(balance.STATUS, errors="coerce")
    balance["late"] = balance.dpd_class.gt(0).where(balance.dpd_class.notna())
    balance["unknown"] = balance.STATUS.eq("X")
    blocks = []
    for months in (6, 12, 24):
        rows = balance.loc[balance.MONTHS_BALANCE.ge(-months)]
        # First summarize each bureau account so long histories do not dominate rates.
        accounts = rows.groupby(["SK_ID_CURR", "SK_ID_BUREAU"]).agg(
            observed=("STATUS", "size"), dpd_max=("dpd_class", "max"),
            late_rate=("late", "mean"), unknown_rate=("unknown", "mean"),
        )
        blocks.append(accounts.groupby(level=0).agg(
            months_observed=("observed", "sum"), worst_dpd=("dpd_max", "max"),
            mean_account_late_rate=("late_rate", "mean"),
            max_account_late_rate=("late_rate", "max"),
            mean_account_unknown_rate=("unknown_rate", "mean"),
        ).add_prefix(f"bureau_balance_{months}m_"))
    del balance
    bureau = bureau.assign(planned_remaining=bureau.DAYS_CREDIT_ENDDATE,
                           revolving=bureau.CREDIT_TYPE.eq("Credit card"))
    for name, rows in (("active", bureau.loc[bureau.CREDIT_ACTIVE.eq("Active")]),
                       ("closed", bureau.loc[bureau.CREDIT_ACTIVE.eq("Closed")])):
        blocks.append(rows.groupby("SK_ID_CURR").agg(
            credit_mean=("AMT_CREDIT_SUM", "mean"), debt_max=("AMT_CREDIT_SUM_DEBT", "max"),
            revolving_count=("revolving", "sum"), remaining_mean=("planned_remaining", "mean"),
        ).add_prefix(f"bureau_{name}_"))

    previous = pd.read_csv(data / "previous_application.csv", usecols=[
        "SK_ID_CURR", "DAYS_DECISION", "NAME_CONTRACT_STATUS", "NAME_CONTRACT_TYPE",
        "AMT_CREDIT", "AMT_APPLICATION", "CNT_PAYMENT", "RATE_DOWN_PAYMENT",
    ])
    previous = previous.loc[previous.DAYS_DECISION.lt(0)].copy()
    previous["refused"] = previous.NAME_CONTRACT_STATUS.eq("Refused")
    previous["approved"] = previous.NAME_CONTRACT_STATUS.eq("Approved")
    previous["amount_gap"] = previous.AMT_CREDIT - previous.AMT_APPLICATION
    for days in (90, 365, 730):
        blocks.append(previous.loc[previous.DAYS_DECISION.ge(-days)].groupby("SK_ID_CURR").agg(
            application_count=("DAYS_DECISION", "size"), refusal_rate=("refused", "mean"),
            approval_rate=("approved", "mean"), credit_mean=("AMT_CREDIT", "mean"),
            credit_std=("AMT_CREDIT", "std"), amount_gap_mean=("amount_gap", "mean"),
            term_mean=("CNT_PAYMENT", "mean"), down_payment_rate_mean=("RATE_DOWN_PAYMENT", "mean"),
        ).add_prefix(f"previous_{days}d_"))
    latest = previous.sort_values("DAYS_DECISION").drop_duplicates("SK_ID_CURR", keep="last")
    blocks.append(latest.set_index("SK_ID_CURR")[
        ["NAME_CONTRACT_STATUS", "NAME_CONTRACT_TYPE", "AMT_CREDIT", "CNT_PAYMENT"]
    ].add_prefix("previous_latest_"))

    cards = pd.read_csv(data / "credit_card_balance.csv", usecols=[
        "SK_ID_CURR", "SK_ID_PREV", "MONTHS_BALANCE", "AMT_BALANCE",
        "AMT_CREDIT_LIMIT_ACTUAL", "AMT_DRAWINGS_CURRENT", "AMT_PAYMENT_CURRENT",
    ])
    cards = cards.loc[cards.MONTHS_BALANCE.lt(0)].copy()
    cards["utilization"] = cards.AMT_BALANCE.div(
        cards.AMT_CREDIT_LIMIT_ACTUAL.where(cards.AMT_CREDIT_LIMIT_ACTUAL.gt(0))
    )
    for months in (3, 12):
        rows = cards.loc[cards.MONTHS_BALANCE.ge(-months)]
        accounts = rows.groupby(["SK_ID_CURR", "SK_ID_PREV"]).agg(
            utilization=("utilization", "mean"),
            payment=("AMT_PAYMENT_CURRENT", "mean"), drawing=("AMT_DRAWINGS_CURRENT", "mean"),
        )
        blocks.append(accounts.groupby(level=0).agg(
            account_utilization_mean=("utilization", "mean"),
            worst_account_utilization=("utilization", "max"),
            drawing_total=("drawing", "sum"), payment_total=("payment", "sum"),
        ).add_prefix(f"card_{months}m_"))
    return pd.concat(blocks, axis=1, verify_integrity=True)
