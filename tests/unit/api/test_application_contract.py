"""Data contract at the API: unknown fields are rejected and every value is checked against the domain (plan item 12)."""

from datetime import date, timedelta

import pytest
from pydantic import ValidationError

from infrastructure.persistence.models.pydantic_schemas import ApplicationSubmission, HousingType

GOOD = {
    "applicant": {"full_name": "Nguyen Van A", "citizen_id": "001099000123", "phone": "0900000123"},
    "birth_date": "1991-03-14",
    "amt_income_total": 180_000_000,
    "amt_credit": 40_000_000,
    "name_income_type": "Working",
    "name_education_type": "Higher education",
    "name_family_status": "Married",
    "name_housing_type": "House / apartment",
}


def _with(**changes):
    return {**GOOD, **changes}


def _bad(**changes):
    with pytest.raises(ValidationError):
        ApplicationSubmission(**_with(**changes))


def _years_ago(years: int, days: int = 0) -> str:
    today = date.today()
    try:
        anniversary = today.replace(year=today.year - years)
    except ValueError:  # today is 29 February
        anniversary = today.replace(year=today.year - years, day=28)
    return (anniversary - timedelta(days=days)).isoformat()


def test_the_documented_example_validates():
    assert ApplicationSubmission(**GOOD).amt_credit == 40_000_000
    assert ApplicationSubmission(**ApplicationSubmission.model_config["json_schema_extra"]["example"]).bureau_consent


def test_unknown_field_is_rejected():
    _bad(unexpected="x")


def test_internal_customer_key_cannot_be_set_by_a_caller():
    _bad(sk_id_curr="100001")


def test_unknown_applicant_field_is_rejected():
    _bad(applicant={**GOOD["applicant"], "email": "a@b.c"})


@pytest.mark.parametrize("field", ["amt_income_total", "amt_credit", "amt_annuity"])
@pytest.mark.parametrize("value", [0, -1, -0.01])
def test_amounts_must_be_positive(field, value):
    _bad(**{field: value})


def test_goods_price_cannot_be_negative():
    _bad(amt_goods_price=-1)


@pytest.mark.parametrize("field,value", [("amt_income_total", 2e12), ("amt_credit", 2e11), ("amt_annuity", 2e11), ("amt_goods_price", 2e11)])
def test_amounts_have_an_upper_bound(field, value):
    _bad(**{field: value})


def test_applicant_must_be_an_adult():
    _bad(birth_date=_years_ago(18, days=-1))  # turns 18 tomorrow
    assert ApplicationSubmission(**_with(birth_date=_years_ago(18)))  # turned 18 today


def test_birth_date_cannot_be_in_the_future_or_implausibly_old():
    _bad(birth_date=(date.today() + timedelta(days=1)).isoformat())
    _bad(birth_date=_years_ago(101, days=1))  # more than 100 full years old
    _bad(birth_date="1850-01-01")


def test_employment_cannot_start_before_working_age_or_in_the_future():
    _bad(employment_start_date="2000-01-01")  # the applicant was 8
    _bad(employment_start_date=(date.today() + timedelta(days=1)).isoformat())
    assert ApplicationSubmission(**_with(employment_start_date="2015-06-01"))


@pytest.mark.parametrize("field,value", [
    ("cnt_children", -1), ("cnt_children", 21), ("own_car_age", -1), ("own_car_age", 81),
    ("flag_own_car", 2), ("flag_mobil", -1), ("occupation_type", ""), ("occupation_type", "x" * 101),
    ("organization_type", "x" * 101),
])
def test_counts_flags_and_text_have_limits(field, value):
    _bad(**{field: value})


@pytest.mark.parametrize("field,value", [
    ("name_contract_type", "Mortgage"), ("name_income_type", "Unemployed"), ("name_education_type", "PhD"),
    ("name_family_status", "Complicated"), ("name_housing_type", "Renting"), ("code_gender", "X"),
])
def test_enums_are_closed(field, value):
    _bad(**{field: value})


def test_every_housing_value_is_accepted_by_the_database_check():
    from pathlib import Path

    sql = Path("services/loan-api/schema/001_create_loan_applications.sql").read_text()
    allowed = sql.split("name_housing_type VARCHAR(50) CHECK (name_housing_type IN (")[1].split("))")[0]
    for housing in HousingType:
        assert f"'{housing.value}'" in allowed


def test_every_income_type_is_accepted_by_the_database_check():
    from pathlib import Path

    from infrastructure.persistence.models.pydantic_schemas import IncomeType

    sql = Path("services/loan-api/schema/001_create_loan_applications.sql").read_text()
    allowed = sql.split("name_income_type VARCHAR(50) CHECK (name_income_type IN (")[1].split("))")[0]
    for income in IncomeType:
        assert f"'{income.value}'" in allowed


def test_document_slots_and_ids_are_checked():
    _bad(document_ids={"document_id_1": "x"})
    _bad(document_ids={"document_id_2": ""})
    _bad(document_ids={"document_id_2": "x" * 256})
    assert ApplicationSubmission(**_with(document_ids={"document_id_2": "abc"}))
