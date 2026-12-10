"""Recent credit behavior in observed, within-account event order."""

import pandas as pd


def repayment_sequences(schedule):
    key = ["SK_ID_CURR", "SK_ID_PREV"]
    ordered = schedule.sort_values([*key, "due", "NUM_INSTALMENT_NUMBER"])
    previous = ordered.groupby(key, sort=False).late.shift()
    # Use adjacent installment numbers so missing events cannot create false transitions.
    adjacent = ordered.groupby(key, sort=False).NUM_INSTALMENT_NUMBER.diff().eq(1)
    ordered["late_transition"] = ordered.late.ne(previous).where(adjacent).astype(float)
    ordered["persistent_late"] = (ordered.late & previous.eq(True)).where(adjacent).astype(float)
    ordered["late_to_current"] = (~ordered.late & previous.eq(True)).where(adjacent).astype(float)
    latest = ordered.groupby(key, sort=False).tail(1).set_index(key)
    recent = ordered.groupby(key, sort=False).tail(3)
    accounts = recent.groupby(key, sort=False).agg(
        late_rate=("late", "mean"), transition_rate=("late_transition", "mean"),
        persistent_rate=("persistent_late", "mean"), recovery_rate=("late_to_current", "mean"),
    )
    accounts = accounts.join(latest[["delay", "paid_ratio", "late"]].add_prefix("latest_"))
    return accounts.groupby(level=0).agg(
        recent_loan_late_rate=("late_rate", "mean"),
        worst_recent_loan_late_rate=("late_rate", "max"),
        recent_transition_rate=("transition_rate", "mean"),
        recent_persistent_late_rate=("persistent_rate", "mean"),
        recent_recovery_rate=("recovery_rate", "mean"),
        latest_loan_delay_mean=("latest_delay", "mean"),
        latest_loan_delay_max=("latest_delay", "max"),
        latest_loan_paid_ratio_mean=("latest_paid_ratio", "mean"),
        fraction_loans_latest_late=("latest_late", "mean"),
    ).add_prefix("seq_installment_")


def credit_card_sequences(data):
    cards = pd.read_csv(data / "credit_card_balance.csv", usecols=[
        "SK_ID_CURR", "SK_ID_PREV", "MONTHS_BALANCE", "AMT_BALANCE",
        "AMT_CREDIT_LIMIT_ACTUAL", "AMT_PAYMENT_CURRENT", "AMT_INST_MIN_REGULARITY",
    ])
    cards = cards.loc[cards.MONTHS_BALANCE.between(-12, -1)].copy()
    cards["utilization"] = cards.AMT_BALANCE.div(
        cards.AMT_CREDIT_LIMIT_ACTUAL.where(cards.AMT_CREDIT_LIMIT_ACTUAL.gt(0))
    )
    cards["payment_to_minimum"] = cards.AMT_PAYMENT_CURRENT.div(
        cards.AMT_INST_MIN_REGULARITY.where(cards.AMT_INST_MIN_REGULARITY.gt(0))
    )
    key = ["SK_ID_CURR", "SK_ID_PREV"]
    monthly = cards.groupby([*key, "MONTHS_BALANCE"], sort=True)[
        ["utilization", "payment_to_minimum"]
    ].mean().reset_index()
    by_account = monthly.groupby(key, sort=False)
    adjacent = by_account.MONTHS_BALANCE.diff().eq(1)
    monthly["utilization_change"] = by_account.utilization.diff().where(adjacent)
    recent = monthly.groupby(key, sort=False).tail(3)
    accounts = recent.groupby(key, sort=False).agg(
        recent_util_change=("utilization_change", "mean"),
        recent_minimum_payment_ratio=("payment_to_minimum", "mean"),
    )
    latest = by_account.tail(1).set_index(key)
    accounts["latest_utilization"] = latest.utilization
    accounts["latest_minimum_payment_ratio"] = latest.payment_to_minimum
    return accounts.groupby(level=0).agg(
        utilization_change_mean=("recent_util_change", "mean"),
        utilization_change_max=("recent_util_change", "max"),
        payment_to_minimum_mean=("recent_minimum_payment_ratio", "mean"),
        latest_utilization_max=("latest_utilization", "max"),
        latest_payment_to_minimum_min=("latest_minimum_payment_ratio", "min"),
    ).add_prefix("seq_card_")
