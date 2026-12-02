"""What the applicant is told: principal reasons for a rejection, the cause of a referral, never a raw code (E14)."""

import yaml
import pytest

from feature_catalog import REASONS_FILE
from feature_catalog.catalog import Catalog
from decisions import fallback
from decisions.reasons import applicant_reasons, known_codes, reason_texts, referral_text
from decisions.recorder import SCORE_ATTACHED
from scoring import engine, policy

LOCALES = ("vi", "en")


def _emitted_codes() -> set[str]:
    catalog = Catalog.load()
    model_codes = {catalog.reason_code(n) for n in catalog.names()} - {None}
    referral = {policy.SCORE_BAND, policy.THIN_FILE, policy.FEATURES_INCOMPLETE, policy.FEATURE_DATA_UNAVAILABLE,
                policy.SCORING_UNAVAILABLE, engine.MODEL_UNAVAILABLE, fallback.FEATURES_INCOMPLETE,
                fallback.SCORING_UNAVAILABLE, SCORE_ATTACHED}
    return model_codes | referral


def test_every_emitted_reason_code_has_vi_and_en_text():
    texts = {**yaml.safe_load(REASONS_FILE.read_text(encoding="utf-8")),
             **yaml.safe_load(REASONS_FILE.with_name("referral_reasons.yaml").read_text(encoding="utf-8"))}
    missing = sorted(c for c in _emitted_codes() if not all((texts.get(c) or {}).get(loc) for loc in LOCALES))
    assert missing == []
    assert _emitted_codes() <= known_codes()


def test_texts_have_no_feature_names_or_numbers():
    names = [n.lower() for n in Catalog.load().names()]
    for code in known_codes():
        for locale in LOCALES:
            text = (reason_texts([code], locale) or referral_text(code, locale))[0]["text"].lower()
            assert not any(n in text for n in names if len(n) > 5)
            assert not any(ch.isdigit() for ch in text)


def test_reasons_are_deduplicated_and_capped_at_four_in_order():
    codes = ["EXT_SCORE_LOW", "EXT_SCORE_LOW", "INCOME_LOW", "PAST_OVERDUE", "INSTALMENT_HIGH", "CREDIT_AMOUNT_HIGH"]
    assert [r["code"] for r in reason_texts(codes, "en")] == ["EXT_SCORE_LOW", "INCOME_LOW", "PAST_OVERDUE", "INSTALMENT_HIGH"]


def test_unknown_code_gets_generic_text_not_the_code():
    assert reason_texts(["NOT_A_CODE"], "en")[0]["text"] == "Your application needs further review"


def test_rejection_uses_latest_row_with_reason_codes():
    rows = [("manual_review", {"reasons": ["score_band"], "reason_codes": ["INCOME_LOW"]}),
            ("rejected", {"reason_codes": ["PAST_OVERDUE", "EXT_SCORE_LOW"]})]
    assert [r["code"] for r in applicant_reasons("rejected", rows, "vi")] == ["PAST_OVERDUE", "EXT_SCORE_LOW"]


def test_approval_shows_no_reasons():
    assert applicant_reasons("approved", [("approved", {"reason_codes": ["INCOME_LOW"]})]) == []


@pytest.mark.parametrize("code", ["thin_file", "features_incomplete", "score_band", "model_unavailable"])
def test_referral_says_a_person_reviews_and_why(code):
    out = applicant_reasons("manual_review", [("manual_review", {"reasons": [code]})], "en")
    assert out[0]["code"] == code
    assert "credit officer" in out[0]["text"].lower()


def test_referral_without_metadata_still_explains():
    assert applicant_reasons("manual_review", [], "vi")[0]["code"] == "score_band"


def test_human_override_does_not_reuse_earlier_model_reasons_or_expose_notes():
    rows = [("approved", {"reason_codes": ["INCOME_LOW"]}),
            ("rejected", {"kind": "override", "reason_code": "OVR_LOCAL_KNOWLEDGE", "note": "internal note"})]
    reasons = applicant_reasons("rejected", rows, "en")
    assert reasons == [{"code": "human_review", "text": "A credit officer reviewed your application and could not approve it"}]
