"""Credit capacity and recent-vs-established behavior features."""


def add_credit_capacity(features):
    pairs = {
        "bureau_debt_to_income": ("bureau_debt_sum", "AMT_INCOME_TOTAL"),
        "bureau_limit_to_income": ("bureau_credit_sum", "AMT_INCOME_TOTAL"),
        "current_annuity_vs_previous": ("AMT_ANNUITY", "prev_annuity_mean"),
        "current_credit_vs_previous_year": ("AMT_CREDIT", "previous_365d_credit_mean"),
        "current_credit_to_income": ("AMT_CREDIT", "AMT_INCOME_TOTAL"),
        "total_credit_to_income": ("AMT_CREDIT", "AMT_INCOME_TOTAL"),
    }
    for key, (num, den) in pairs.items():
        denominator = features[den].where(features[den].gt(0))
        numerator = features[num]
        if key == "total_credit_to_income":
            numerator = numerator + features["bureau_debt_sum"]
        features[key] = numerator.div(denominator)
    for key, short, long in (
        ("repayment_late_rate_change", "installment_90d_average_loan_late_rate",
         "installment_730d_average_loan_late_rate"),
        ("repayment_paid_ratio_change", "installment_90d_average_loan_paid_ratio",
         "installment_730d_average_loan_paid_ratio"),
        ("bureau_late_rate_change", "bureau_balance_6m_mean_account_late_rate",
         "bureau_balance_24m_mean_account_late_rate"),
        ("card_utilization_change", "card_3m_account_utilization_mean",
         "card_12m_account_utilization_mean"),
        ("previous_refusal_rate_change", "previous_90d_refusal_rate",
         "previous_730d_refusal_rate"),
    ):
        features[key] = features[short] - features[long]
