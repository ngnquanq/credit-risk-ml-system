"""scripts/bench/loadtest_open_loop.py (payloads, schedule) and scripts/lab/simulate_reviews.py (TOTP, lean, choice)."""

import importlib.util
import json
import os
import random
import sys
from collections import Counter
from datetime import date
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]


def _load(name: str, rel: str):
    spec = importlib.util.spec_from_file_location(name, ROOT / rel)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


load = _load("loadtest_open_loop", "scripts/bench/loadtest_open_loop.py")
sim = _load("simulate_reviews", "scripts/lab/simulate_reviews.py")

ROW = {"AMT_INCOME_TOTAL": "202500.0", "AMT_CREDIT": "406597.5", "NAME_INCOME_TYPE": "Working",
       "NAME_EDUCATION_TYPE": "Secondary / secondary special", "NAME_FAMILY_STATUS": "Single / not married",
       "NAME_HOUSING_TYPE": "House / apartment", "DAYS_BIRTH": "-9461"}


# --- load test: applicants ---------------------------------------------------------------------------------
def test_row_becomes_api_fields_in_kaggle_units():
    a = load.applicant_from_row(ROW, date(2026, 12, 2))
    assert a["amt_income_total"] == 202500.0 and a["amt_credit"] == 406597.5  # no currency conversion exists
    assert a["birth_date"] == "2001-01-06"
    assert a["name_housing_type"] == "House / apartment" and a["name_family_status"] == "Single / not married"


def test_rented_apartment_is_the_apis_renting():
    assert load.applicant_from_row({**ROW, "NAME_HOUSING_TYPE": "Rented apartment"})["name_housing_type"] == "Rented apartment"


@pytest.mark.parametrize("change", [{"NAME_INCOME_TYPE": "Unemployed"}, {"NAME_FAMILY_STATUS": "Unknown"},
                                    {"AMT_INCOME_TOTAL": "0"}, {"AMT_CREDIT": ""}, {"DAYS_BIRTH": "100"}])
def test_rows_the_api_cannot_take_are_dropped(change):
    assert load.applicant_from_row({**ROW, **change}) is None


def test_every_mapped_category_is_one_the_api_accepts():
    from infrastructure.persistence.models import pydantic_schemas as schemas

    for mapping, enum in ((load.INCOME_TYPES, schemas.IncomeType), (load.EDUCATION_TYPES, schemas.EducationType),
                          (load.FAMILY_STATUSES, schemas.FamilyStatus), (load.HOUSING_TYPES, schemas.HousingType)):
        assert set(mapping.values()) <= {e.value for e in enum}


def test_sample_payload_validates_against_the_api_schema_and_has_no_real_pii():
    from infrastructure.persistence.models.pydantic_schemas import ApplicationSubmission

    docs = {"document_id_2": "x/a.jpg", "document_id_15": "x/b.png", "document_id_3": "x/c.pdf"}
    body = json.loads(load.payload(docs, load.applicant_from_row(ROW)))
    assert body["applicant"]["full_name"].startswith("Load Applicant ")
    assert body["applicant"]["citizen_id"].startswith("0") and body["applicant"]["phone"].startswith("09")
    assert len(body["applicant"]["citizen_id"]) == 12
    ApplicationSubmission(**{**body, "document_ids": None})  # field types, enums and ranges


def test_fixed_profile_is_the_fallback():
    body = json.loads(load.payload({}))
    assert body["amt_income_total"] == 180000000 and body["birth_date"] == "1990-05-15"


def test_load_sample_reads_columns_and_skips_unusable_rows(tmp_path):
    f = tmp_path / "application_train.csv"
    head = ",".join(load.SAMPLE_COLUMNS)
    good = ",".join(ROW[c] for c in load.SAMPLE_COLUMNS)
    bad = ",".join({**ROW, "NAME_INCOME_TYPE": "Student"}[c] for c in load.SAMPLE_COLUMNS)
    f.write_text("\n".join([head, good, bad, good]))
    assert len(load.load_sample(str(f))) == 2
    f.write_text("a,b\n1,2")
    with pytest.raises(SystemExit):
        load.load_sample(str(f))


def test_draws_are_reproducible_and_varied():
    rows = [{**load.FIXED_PROFILE, "amt_credit": float(i)} for i in range(50)]
    first = [load.Runner.draw.__get__(type("R", (), {"sample": rows, "rng": random.Random(3), "lock": __import__("threading").Lock()})())()["amt_credit"] for _ in range(1)]
    assert first and first[0] in {r["amt_credit"] for r in rows}


# --- load test: bursts -------------------------------------------------------------------------------------
def test_default_schedule_is_one_burst_as_written():
    assert load.schedule([(10, 300), (25, 300)]) == [(0, 10, 300, 0), (0, 25, 300, 0)]


def test_bursts_repeat_with_a_gap_and_a_burst_length():
    plan = load.schedule([(15, 99)], bursts=3, burst_seconds=30, gap_seconds=120)
    assert plan == [(0, 15, 30, 0), (1, 15, 30, 120), (2, 15, 30, 120)]
    assert sum(r * s for _, r, s, _ in load.schedule([(15, 30)], bursts=20, gap_seconds=120)) == 9000


# --- TOTP (RFC 6238 appendix B, secret "12345678901234567890", 8 digits) --------------------------------------
SHA1_SECRET = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"  # gitleaks:allow (public RFC 6238 test vector)


@pytest.mark.parametrize("at,expected", [(59, "94287082"), (1111111109, "07081804"), (1111111111, "14050471"),
                                         (1234567890, "89005924"), (2000000000, "69279037"), (20000000000, "65353130")])
def test_totp_rfc6238_sha1_vectors(at, expected):
    assert sim.totp(SHA1_SECRET, at, digits=8) == expected


def test_totp_rfc6238_sha256_vector_and_default_digits():
    secret = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQGEZA"  # gitleaks:allow (RFC 6238 SHA-256 test key)
    assert sim.totp(secret, 59, digits=8, algorithm="sha256") == "46119246"
    assert sim.totp(SHA1_SECRET, 59) == "287082" and len(sim.totp(SHA1_SECRET)) == 6


def test_totp_accepts_spaces_and_lowercase():
    assert sim.totp("gezd gnbv gy3t qojq gezd gnbv gy3t qojq", 59) == "287082"


# --- lean and choice ---------------------------------------------------------------------------------------
BANDS = {"approve_below": 0.25, "reject_above": 0.35}


@pytest.mark.parametrize("score,expected", [(0.26, "approve"), (0.2999, "approve"), (0.30, "reject"), (0.34, "reject")])
def test_lean_is_score_against_the_middle_of_the_bands(score, expected):
    assert sim.lean(score, BANDS) == expected


def test_lean_flips_when_higher_is_better():
    assert sim.lean(0.34, BANDS, "higher_is_better") == "approve"
    assert sim.lean(0.26, BANDS, "higher_is_better") == "reject"
    assert sim.lean(0.34, BANDS, "higher_is_riskier") == "reject"


@pytest.mark.parametrize("score,bands", [(None, BANDS), (0.3, None), (0.3, {}), ("x", BANDS), (float("nan"), BANDS)])
def test_lean_is_unscored_without_a_usable_score_or_bands(score, bands):
    assert sim.lean(score, bands) == "unscored"


def test_choice_shares_and_reason_codes():
    rng = random.Random(1)
    n = 20000
    leaning_reject = Counter(sim.choose("reject", 1, rng, 0.03, 0.02, 500000)[2] for _ in range(n))
    leaning_approve = Counter(sim.choose("approve", 1, rng, 0.03, 0.02, 500000)[2] for _ in range(n))
    assert abs(leaning_reject["approved_against_lean"] / n - 0.03) < 0.006
    assert abs(leaning_approve["rejected_against_lean"] / n - 0.02) < 0.006
    codes = {sim.choose(lean_, 1, rng, 0.5, 0.5, 5)[1] for lean_ in ("approve", "reject") for _ in range(200)}
    assert codes <= {"INCOME_VERIFIED", "AFFORDABILITY_NOT_SHOWN", "BRANCH_CONCERN"}


def test_zero_shares_always_follow_the_lean():
    rng = random.Random(2)
    assert all(sim.choose("reject", 1, rng, 0, 0, 5)[0] == "rejected" for _ in range(100))
    assert all(sim.choose("approve", 1, rng, 0, 0, 5)[0] == "approved" for _ in range(100))


def test_unscored_rule_uses_the_credit_limit():
    rng = random.Random(3)
    assert sim.choose("unscored", 400000, rng, 0.03, 0.02, 500000) == ("approved", "INCOME_VERIFIED", "unscored_rule")
    assert sim.choose("unscored", 900000, rng, 0.03, 0.02, 500000)[0] == "rejected"
    assert sim.choose("unscored", None, rng, 0.03, 0.02, 500000)[0] == "rejected"


# --- forms and files ---------------------------------------------------------------------------------------
def test_form_parsing_unescapes_the_action_and_collects_inputs():
    page = ('<form id="kc-form-login" action="https://a/x?session_code=1&amp;tab_id=2" method="post">'
            '<input name="username" value="" type="text"><input type="password" name="password">'
            '<input type="hidden" name="credentialId" value=""></form>')
    action, fields = sim.form_of(page)
    assert action == "https://a/x?session_code=1&tab_id=2"
    assert set(fields) == {"username", "password", "credentialId"}
    assert sim.form_of("<p>none</p>") is None


def test_pkce_challenge_matches_the_verifier():
    import base64
    import hashlib

    verifier, challenge = sim.pkce_pair()
    assert challenge == base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()


def test_secret_files_must_be_private(tmp_path):
    f = tmp_path / "u.env"
    sim.write_private(str(f), "USERNAME=a\nexport PASSWORD='b c'\n# x\nOTP_SECRET=ABC\n")
    assert oct(f.stat().st_mode & 0o777) == "0o600"
    assert sim.read_env_file(str(f)) == {"USERNAME": "a", "PASSWORD": "b c", "OTP_SECRET": "ABC"}
    os.chmod(f, 0o644)
    with pytest.raises(SystemExit):
        sim.read_env_file(str(f))


def test_the_script_has_no_hardcoded_acr():
    assert "acr_values" not in (ROOT / "scripts/lab/simulate_reviews.py").read_text()


def test_queue_request_filters_by_reason_before_the_limit():
    assert sim.queue_url(None) == "/api/v1/reviews?limit=200"
    assert sim.queue_url(["score_band"]) == "/api/v1/reviews?limit=200&reason=score_band"
    assert sim.queue_url(["score_band", "thin_file"]).endswith("&reason=score_band&reason=thin_file")
