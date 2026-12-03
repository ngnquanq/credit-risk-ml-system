# ADR-0024: Bureau segment and input coverage rules; no thin-file model yet

## Status

Proposed. Awaiting the project owner's approval.

## Date

2026-12-02

## Deciders

Project owner (solution architect, data/ML architect).

## Serves

- **Outcomes:** [O2 Every application ends in a clear decision](../01-business/business-outcomes.md#o2-every-application-ends-in-a-clear-decision), no automatic decision on a file the model was not built for
- **Epics:** [E6 Fair, governed credit model](../02-product/epics.md#e6-fair-governed-credit-model), [E5 Decision delivery](../03-handoff/E5-decision-delivery.md)
- **Quality attributes:** auditability, safety of automatic decisions, testability in the lab

## Context

The champion is trained on Kaggle applicants, most of whom have bureau records. A new applicant of this system has a fresh customer reference that no bureau holds, so the bureau lookup finds nothing and the bureau and external-score inputs are empty. The model still returns a probability (trees route a missing value down a default branch), and the policy bands then approve or reject on a score that rests on application fields alone. Nothing in the decision says how complete the evidence was.

Facts about the current path:

- `bureau_consumer` reads `application_external.bureau` by `SK_ID_CURR` and publishes the raw records to `hc.application_ext_raw`; the Flink job `bureau_aggregation_etl` aggregates them to `hc.application_ext` (key `sk_id_curr`, includes `BUREAU_TOTAL_COUNT`) and Feast serves them. The bureau job's output schema is fixed; adding a field to it means resubmitting the job.
- `BUREAU_TOTAL_COUNT` is in the Feast external view but is not a model input, so a bundle does not fetch it.
- One application per customer is enforced by the API (409), so a "returning customer" with an earlier application cannot submit again today.

## Decision

1. **Bureau segment** of an application, from the number of trade lines: `no_hit` (none), `thin` (fewer than 2; Siddiqi, *Intelligent Credit Scoring*, ch. 6, p. 106) or `thick`. The threshold is configuration (`SCORING_THIN_FILE_TRADES`, `BUREAU_THIN_TRADES`). Scoring derives it from `BUREAU_TOTAL_COUNT`, read in the same Feast call as the model inputs (`SCORING_SEGMENT_FEATURE`), so there is no new lookup and no Flink change. The bureau consumer also writes `bureau_segment` and `bureau_trades` on the raw topic, as codes and counts only, for readers of that topic and the logs. A segment that cannot be read (the count is not in the registry) is `unknown` and the thin-file rule stays off.
2. **Input coverage**: present over required model inputs, counted over the input groups an applicant of this kind can have (four decimals). The application form, bureau and external scores are expected of every applicant; internal history groups (`previous_application`, `pos_cash`, and any other group derived from the bundle's feature names) are expected only for a returning customer (`returning_customer`, default false; no source sets it yet). A new customer is therefore not penalised for history it cannot have. The raw share over every input is recorded beside it as `feature_coverage_all`. `missing_groups` lists the expected groups with no value at all (`bureau`, `external_scores`, `application`, and the history groups for a returning customer).
3. **Policy**, in `services/scoring/policy.py`, before any score is used and with the existing no-score path (`decide_unavailable`; status `manual_review`, never an approval):
   - `no_hit` or `thin` without history with us: reason `thin_file`.
   - coverage (over the expected groups) below `SCORING_COVERAGE_FLOOR` (default 0.6): reason `features_incomplete`.
   Both are on by default and switchable (`SCORING_THIN_FILE_REVIEW`, a floor of 0). The bands are not changed. A referral by these rules carries no score; shadow scoring runs as before and is reported. Metrics: `scoring_file_referrals_total{reason}`, `scoring_bureau_segment_total{segment}`, `scoring_feature_coverage_ratio`.
4. **Evidence**: the decision metadata and `decision_reporting_feed` (migration 017) carry `bureau_segment`, `feature_coverage` (expected groups) and `missing_groups` (`feature_coverage_all` stays in the metadata only); the warehouse mirror and the monitoring job use them.
5. **Monitoring**: score PSI and CSI are computed only over eligible decisions (full coverage, or a thick bureau file; events from before this ADR count as eligible). A thin file is routed without a score, so mixing it in would make a change in applicant mix look like model drift. The eligible share, mean coverage and segment mix are published beside the PSI (`model_monitoring_summary_daily`).
6. **No separate thin-file or application-only model now.** A model for applicants without bureau data is a different scorecard with its own development sample, validation and fairness review, and the Kaggle data has no population labelled that way to build it on. Until then these applicants go to people, who also produce the outcomes such a model would later learn from. Revisit when review outcomes for thin files exist in volume.
7. **Lab bureau simulation** (`BUREAU_PROVIDER=kaggle-sim`, default `clickhouse`): a configurable share (`BUREAU_SIM_SHARE`) of customer references maps deterministically (hash of the reference and a salt) to a Kaggle applicant that has bureau records. The consumer reads that applicant's records and external scores and publishes them under the new application's id, replacing the borrowed id in every record. The normal Flink, Feast and scoring path then computes real features for the new application. The seam is the provider chosen by environment, like `APP_PII_KEY_PROVIDER=local|kms`.

## Alternatives Considered

| Option | Pros | Cons |
|--------|------|------|
| Rules before scoring, thin files to review (chosen) | Honest about evidence; no change to model or bands; reviewers get the cases the model cannot judge | A larger referral share while most applicants are new |
| Lower or widen the bands for thin files | Fewer referrals | Hides the missing evidence inside the score; changes policy without a model |
| Thin-file model now | Automatic decisions for thin files | No labelled thin-file sample; second scorecard to validate and monitor |
| Write the segment from the Flink job | Segment in the store | The job's output schema is fixed; a resubmit for a derived code |
| Write simulated features straight into the online store | Simple | Skips the real path (Flink, Feast), which is what the lab must exercise |

## Consequences

### Positive

- Every decision records how complete its evidence was; reviewers and BI can slice by segment and coverage.
- No automatic approve or reject on a no-hit file or on mostly empty inputs.
- Monitoring compares like with like.

### Negative

- Until bureau data exists for real applicants, most decisions are referrals. That is the correct statement of what the model can judge, and it loads the review queue.
- The same rule is written twice (consumer and scoring) because they are separate packages; both read one threshold meaning.

### Risks

- `missing_groups` from a readiness timeout (`application`, `external`, `dwh`) and from scoring (`bureau`, `external_scores`, ...) share a column. Both are codes; read them together with the reason.
- The simulator selected outside dev. Mitigation: it needs `BUREAU_SIM_ENVIRONMENT=dev` as well, and a test fails if any target or Terraform file sets `BUREAU_PROVIDER`.

## Compliance

- `tests/unit/scoring/test_file_rules.py` (segment, coverage, policy outcomes, event fields), `tests/unit/infrastructure/test_bureau_sim.py` (mapping determinism, share, guard, no borrowed id on the topic, no target selects the simulator), `tests/unit/infra/test_file_coverage_migration.py` (017 columns, codes only, wiring), `tests/unit/model_lifecycle/monitoring/test_file_coverage.py` (eligible events only).
