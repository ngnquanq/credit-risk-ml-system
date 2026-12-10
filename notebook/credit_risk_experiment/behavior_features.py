"""Features from repayment episodes and development-only applicant peers."""

import pandas as pd


def installment_windows(data, *, sequences=False):
    rows = pd.read_csv(data / "installments_payments.csv", usecols=[
        "SK_ID_CURR", "SK_ID_PREV", "NUM_INSTALMENT_NUMBER", "NUM_INSTALMENT_VERSION",
        "DAYS_INSTALMENT", "DAYS_ENTRY_PAYMENT", "AMT_INSTALMENT", "AMT_PAYMENT",
    ])
    rows = rows.loc[rows.DAYS_ENTRY_PAYMENT.lt(0) & rows.DAYS_INSTALMENT.lt(0)]
    keys = ["SK_ID_CURR", "SK_ID_PREV", "NUM_INSTALMENT_NUMBER"]
    schedule = rows.groupby([*keys, "NUM_INSTALMENT_VERSION"], sort=False).agg(
        due=("DAYS_INSTALMENT", "max"), paid_day=("DAYS_ENTRY_PAYMENT", "max"),
        due_amount=("AMT_INSTALMENT", "max"), paid_amount=("AMT_PAYMENT", "sum"),
    ).reset_index()
    schedule = schedule.sort_values("NUM_INSTALMENT_VERSION").drop_duplicates(keys, keep="last")
    schedule["delay"] = (schedule.paid_day - schedule.due).clip(lower=0)
    schedule["late"] = schedule.delay.gt(0)
    schedule["late_30"] = schedule.delay.ge(30)
    schedule["paid_ratio"] = schedule.paid_amount.div(
        schedule.due_amount.where(schedule.due_amount.gt(0))
    )
    schedule["last_late_due"] = schedule.due.where(schedule.late)
    periods = []
    for days in (90, 365, 730):
        recent = schedule.loc[schedule.due.ge(-days)]
        per_loan = recent.groupby(["SK_ID_CURR", "SK_ID_PREV"], sort=False).agg(
            count=("due", "size"), max_delay=("delay", "max"), late_rate=("late", "mean"),
            late_30_rate=("late_30", "mean"), paid_ratio=("paid_ratio", "mean"),
            latest_late_day=("last_late_due", "max"),
        )
        periods.append(per_loan.groupby(level=0).agg(
            observed_count=("count", "sum"), worst_delay=("max_delay", "max"),
            average_loan_late_rate=("late_rate", "mean"),
            worst_loan_30dpd_rate=("late_30_rate", "max"),
            average_loan_paid_ratio=("paid_ratio", "mean"),
            latest_late_day=("latest_late_day", "max"),
        ).add_prefix(f"installment_{days}d_"))
    latest = schedule.sort_values("due").drop_duplicates("SK_ID_CURR", keep="last")
    periods.append(latest.set_index("SK_ID_CURR")[["delay", "paid_ratio"]].add_prefix("last_installment_"))
    if sequences:
        from loan_sequences import repayment_sequences

        periods.append(repayment_sequences(schedule))
    return pd.concat(periods, axis=1, verify_integrity=True)


def add_peer_ratios(features, train):
    # Fit peer statistics on train rows only. No target values enter these statistics.
    measures = ["AMT_INCOME_TOTAL", "AMT_ANNUITY", "AMT_CREDIT", "EXT_SOURCE_2"]
    for key in ("ORGANIZATION_TYPE", "OCCUPATION_TYPE", "NAME_INCOME_TYPE"):
        reference = features.loc[train].groupby(key, observed=True)
        medians = reference[measures].median().loc[reference.size().ge(100)]
        for measure in measures:
            median = features[key].map(medians[measure]).astype(float)
            features[f"{measure}_vs_{key}"] = features[measure].div(median.where(median.gt(0)))


def add_peer_target_rates(features, target, train, evaluation):
    """Encode train out of fold and apply train-only mappings to evaluation."""
    from sklearn.preprocessing import TargetEncoder

    categories = features[[
        "ORGANIZATION_TYPE", "OCCUPATION_TYPE", "NAME_EDUCATION_TYPE",
        "NAME_INCOME_TYPE", "NAME_HOUSING_TYPE", "REGION_RATING_CLIENT_W_CITY",
        "previous_latest_NAME_CONTRACT_STATUS", "previous_latest_NAME_CONTRACT_TYPE",
    ]].astype("string").fillna("__missing__")
    for left, right in (
        ("ORGANIZATION_TYPE", "OCCUPATION_TYPE"),
        ("NAME_INCOME_TYPE", "NAME_EDUCATION_TYPE"),
        ("NAME_HOUSING_TYPE", "REGION_RATING_CLIENT_W_CITY"),
        ("previous_latest_NAME_CONTRACT_STATUS", "previous_latest_NAME_CONTRACT_TYPE"),
    ):
        categories[f"{left}__{right}"] = categories[left] + "|" + categories[right]
    encoder = TargetEncoder(target_type="binary", smooth=100, cv=5, random_state=42)
    names = [f"oof_rate_{name}" for name in categories]
    development = encoder.fit_transform(categories.loc[train], target.loc[train])
    later = encoder.transform(categories.loc[evaluation])
    mappings = pd.concat([
        pd.DataFrame(development, index=train, columns=names),
        pd.DataFrame(later, index=evaluation, columns=names),
    ], verify_integrity=True)
    return features.join(mappings, validate="one_to_one")
