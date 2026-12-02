# Adverse-action reasons

What an applicant is told when an application is rejected or sent to a person, how the reasons are chosen, and who owns the texts.

## Method

1. Scoring asks Triton for TreeSHAP values next to the probability of default. The values are checked for additivity against the model margin; a row that does not add up yields no reason codes (the decision still stands).
2. Each feature maps to a reason code through `reason_map.json` (generated from `contracts/feature_catalog`). Protected, sensitive and proxy features have no code and can never appear, even when they contribute most.
3. Only risk-increasing contributions count. TreeSHAP is measured against the model's expected output over its development data, so a positive value is distance above the development-population average (Siddiqi ch. 10, pp. 244-246). The bundle does not carry per-feature population means, so no separate average is subtracted; this is the stated choice.
4. Contributions are summed per reason code (the three external scores are one reason), sorted largest first with ties broken by code, so the order is stable. At most four codes are kept (`max_reason_codes`).
5. The Loan API decision endpoint turns codes into text in the applicant's language (`Accept-Language`, default Vietnamese): up to four distinct reasons for a rejection, taken from the latest status row that carries codes; nothing for an approval.
6. A referral (`manual_review`) shows why a person reviews it, from `contracts/feature_catalog/referral_reasons.yaml`: `thin_file`, `features_incomplete`, `score_band`, `feature_data_unavailable`, `scoring_unavailable`, `model_unavailable`. A referral is not a refusal and the text says so. The response shape is unchanged: `reasons` is a list of `{code, text}`.
7. The applicant portal shows the rejection reasons, or the referral reason, and for rejections how to ask for a review (contact the receiving unit with the application reference).

## Catalog ownership

- Model reasons: `contracts/feature_catalog/reasons.yaml`. Referral reasons: `contracts/feature_catalog/referral_reasons.yaml`. Owner: credit policy, with engineering reviewing wording for plain language (no feature names, no scores, no numbers, describes the assessment never the person).
- A new feature reason code or a new referral cause needs vi and en text in the same change. `tests/unit/decisions/test_applicant_reasons.py` enumerates every code the catalog, policy, engine and fallbacks can emit and fails on a missing text.

## Before production

- Compliance sign-off on the reason wording and on the principal-reason method (ECOA / Regulation B style notice requirements, Siddiqi ch. 2 p. 31, and the equivalent local consumer-credit rules). Record the signer and date here: not yet signed.
- Legal confirmation of the timing and channel of the notice, and of the review-request route for rejected applicants.
- Re-check the wording whenever the feature set or the reason map changes.
