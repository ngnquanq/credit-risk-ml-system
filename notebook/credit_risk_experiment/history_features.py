"""Build pre-application credit history aggregates at applicant grain."""

import pandas as pd


def history_features(data):
    previous = pd.read_csv(data / "previous_application.csv", usecols=[
        "SK_ID_CURR", "SK_ID_PREV", "DAYS_DECISION", "NAME_CONTRACT_STATUS",
        "NAME_CONTRACT_TYPE", "AMT_APPLICATION", "AMT_CREDIT", "AMT_ANNUITY",
    ])
    previous = previous.loc[previous.DAYS_DECISION.lt(0)].copy()
    previous["approved"] = previous.NAME_CONTRACT_STATUS.eq("Approved")
    previous["refused"] = previous.NAME_CONTRACT_STATUS.eq("Refused")
    previous["consumer"] = previous.NAME_CONTRACT_TYPE.eq("Consumer loans") & previous.approved
    previous["approved_ratio"] = previous.AMT_CREDIT.div(
        previous.AMT_APPLICATION.where(previous.AMT_APPLICATION.gt(0))
    ).where(previous.approved)
    prior = previous.groupby("SK_ID_CURR").agg(
        prev_count=("SK_ID_PREV", "nunique"),
        prev_refused_rate=("refused", "mean"),
        prev_consumer_count=("consumer", "sum"),
        prev_latest_day=("DAYS_DECISION", "max"),
        prev_approval_ratio_mean=("approved_ratio", "mean"),
        prev_annuity_mean=("AMT_ANNUITY", "mean"),
    )

    bureau = pd.read_csv(data / "bureau.csv", usecols=[
        "SK_ID_CURR", "SK_ID_BUREAU", "DAYS_CREDIT", "DAYS_CREDIT_UPDATE", "CREDIT_ACTIVE",
        "CREDIT_DAY_OVERDUE", "AMT_CREDIT_SUM", "AMT_CREDIT_SUM_DEBT",
        "AMT_CREDIT_SUM_OVERDUE", "CNT_CREDIT_PROLONG",
    ])
    bureau = bureau.loc[bureau.DAYS_CREDIT.lt(0) & bureau.DAYS_CREDIT_UPDATE.lt(0)].copy()
    bureau["active"] = bureau.CREDIT_ACTIVE.eq("Active")
    bureau["recent_open"] = bureau.DAYS_CREDIT.ge(-180)
    bureau["debt"] = bureau.AMT_CREDIT_SUM_DEBT.where(bureau.AMT_CREDIT_SUM.gt(0))
    bureau["credit"] = bureau.AMT_CREDIT_SUM.where(bureau.debt.notna())
    credit = bureau.groupby("SK_ID_CURR").agg(
        bureau_count=("SK_ID_BUREAU", "nunique"),
        bureau_active_count=("active", "sum"),
        bureau_recent_open_count=("recent_open", "sum"),
        bureau_latest_open_day=("DAYS_CREDIT", "max"),
        bureau_oldest_open_day=("DAYS_CREDIT", "min"),
        bureau_overdue_days_max=("CREDIT_DAY_OVERDUE", "max"),
        bureau_overdue_amount_max=("AMT_CREDIT_SUM_OVERDUE", "max"),
        bureau_prolong_count=("CNT_CREDIT_PROLONG", "sum"),
        bureau_debt_sum=("debt", "sum"), bureau_credit_sum=("credit", "sum"),
    )
    credit["bureau_debt_ratio"] = credit.bureau_debt_sum.div(
        credit.bureau_credit_sum.where(credit.bureau_credit_sum.gt(0))
    )

    payments = pd.read_csv(data / "installments_payments.csv", usecols=[
        "SK_ID_CURR", "SK_ID_PREV", "NUM_INSTALMENT_NUMBER", "NUM_INSTALMENT_VERSION",
        "DAYS_INSTALMENT", "DAYS_ENTRY_PAYMENT", "AMT_INSTALMENT", "AMT_PAYMENT",
    ])
    # Use observed payments and exclude installments scheduled on or after decision day.
    observed = payments.loc[
        payments.DAYS_ENTRY_PAYMENT.lt(0) & payments.DAYS_INSTALMENT.lt(0)
    ]
    by_installment = observed.groupby([
        "SK_ID_CURR", "SK_ID_PREV", "NUM_INSTALMENT_NUMBER", "NUM_INSTALMENT_VERSION",
    ]).agg(
        due=("DAYS_INSTALMENT", "max"), last_payment=("DAYS_ENTRY_PAYMENT", "max"),
        paid=("AMT_PAYMENT", "sum"), scheduled=("AMT_INSTALMENT", "max"),
    ).reset_index()
    # Keep the latest observed schedule version for each installment ordinal.
    by_installment = by_installment.sort_values("NUM_INSTALMENT_VERSION").drop_duplicates(
        ["SK_ID_CURR", "SK_ID_PREV", "NUM_INSTALMENT_NUMBER"], keep="last"
    )
    by_installment["delay"] = (by_installment.last_payment - by_installment.due).clip(lower=0)
    by_installment["late"] = by_installment.delay.gt(0)
    by_installment["late_30"] = by_installment.delay.ge(30)
    by_installment["underpaid"] = by_installment.paid.lt(by_installment.scheduled)
    repayment = by_installment.groupby("SK_ID_CURR").agg(
        payment_observed_count=("due", "size"),
        payment_delay_mean=("delay", "mean"),
        payment_delay_max=("delay", "max"),
        payment_late_rate=("late", "mean"),
        payment_30dpd_rate=("late_30", "mean"),
        payment_underpaid_rate=("underpaid", "mean"),
    )
    pos = pd.read_csv(data / "POS_CASH_balance.csv", usecols=[
        "SK_ID_CURR", "SK_ID_PREV", "MONTHS_BALANCE", "SK_DPD", "SK_DPD_DEF",
    ])
    pos = pos.loc[pos.MONTHS_BALANCE.lt(0)].copy()
    pos["late"] = pos.SK_DPD.gt(0)
    pos["dpd_recent"] = pos.SK_DPD.where(pos.MONTHS_BALANCE.ge(-6))
    pos_summary = pos.groupby("SK_ID_CURR").agg(
        pos_accounts=("SK_ID_PREV", "nunique"),
        pos_latest_month=("MONTHS_BALANCE", "max"),
        pos_max_dpd=("SK_DPD", "max"),
        pos_max_dpd_recent=("dpd_recent", "max"),
        pos_default_dpd_max=("SK_DPD_DEF", "max"),
        pos_late_rate=("late", "mean"),
    )
    cards = pd.read_csv(data / "credit_card_balance.csv", usecols=[
        "SK_ID_CURR", "SK_ID_PREV", "MONTHS_BALANCE", "AMT_BALANCE",
        "AMT_CREDIT_LIMIT_ACTUAL", "SK_DPD",
    ])
    cards = cards.loc[cards.MONTHS_BALANCE.lt(0)].copy()
    cards["utilization"] = cards.AMT_BALANCE.div(
        cards.AMT_CREDIT_LIMIT_ACTUAL.where(cards.AMT_CREDIT_LIMIT_ACTUAL.gt(0))
    )
    cards["recent_utilization"] = cards.utilization.where(cards.MONTHS_BALANCE.ge(-6))
    card_summary = cards.groupby("SK_ID_CURR").agg(
        card_accounts=("SK_ID_PREV", "nunique"),
        card_latest_month=("MONTHS_BALANCE", "max"),
        card_dpd_max=("SK_DPD", "max"),
        card_utilization_mean=("utilization", "mean"),
        card_utilization_max=("utilization", "max"),
        card_recent_utilization_mean=("recent_utilization", "mean"),
    )
    return pd.concat([prior, credit, repayment, pos_summary, card_summary], axis=1,
                     verify_integrity=True)
