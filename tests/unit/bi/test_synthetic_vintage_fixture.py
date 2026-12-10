"""Contract checks for the isolated synthetic booking/repayment vintage fixture."""

import json
from pathlib import Path


FIXTURE = Path(__file__).parent / "fixtures" / "synthetic_vintage.json"


def test_synthetic_vintage_kpis_use_observed_month_on_book_denominators():
    fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
    loans = fixture["loans"]
    expected = fixture["expected"]
    month_on_book = fixture["month_on_book"]
    cohort_month = fixture["cohort_month"]
    cohort_year, cohort_number = map(int, cohort_month.split("-"))
    observation_month_number = cohort_number + month_on_book
    observation_year = cohort_year + (observation_month_number - 1) // 12
    observation_month_number = (observation_month_number - 1) % 12 + 1
    observation_month = f"{observation_year:04d}-{observation_month_number:02d}"

    booked = [loan for loan in loans if loan["booked_at"][:7] == cohort_month]
    observed = [loan for loan in booked if loan["snapshot_month"] == observation_month]
    dpd_30_plus = [loan for loan in observed if loan["days_past_due"] >= 30]

    assert month_on_book == 1
    assert len(booked) == expected["booked_loan_count"]
    assert sum(loan["booked_principal"] for loan in booked) == expected["booked_principal"]
    assert len(observed) == expected["observed_loan_count"]
    assert len(dpd_30_plus) == expected["dpd_30_plus_loan_count"]
    assert len(dpd_30_plus) / len(observed) == expected["dpd_30_plus_rate"]

    principal_outstanding = sum(loan["principal_outstanding"] for loan in observed)
    dpd_30_plus_principal = sum(loan["principal_outstanding"] for loan in dpd_30_plus)
    assert principal_outstanding == expected["principal_outstanding"]
    assert dpd_30_plus_principal == expected["dpd_30_plus_principal"]
    assert dpd_30_plus_principal / principal_outstanding == expected["dpd_30_plus_principal_rate"]
