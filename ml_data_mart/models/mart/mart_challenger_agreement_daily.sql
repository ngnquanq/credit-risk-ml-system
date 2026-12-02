{{
  config(
    materialized='table',
    engine='MergeTree()',
    order_by='(decision_date, model_version, challenger_version)',
    description='Daily champion/challenger agreement before outcomes exist: pairs, rank correlation, score gap'
  )
}}

{#
  Before repayment outcomes mature, compare rank order and score level of the two models on the same applications
  (Siddiqi ch. 10, ch. 12): Spearman rank correlation (rankCorr), mean absolute score difference, decision agreement.
#}
SELECT
    decision_date,
    model_version,
    ifNull(shadow_model_version, '') AS challenger_version,
    count() AS pairs,
    rankCorr(toFloat64(score), toFloat64(shadow_score)) AS rank_correlation,
    avg(abs(toFloat64(score) - toFloat64(shadow_score))) AS mean_abs_score_gap,
    countIf(
        multiIf(recommendation = 'approved', 'APPROVE', recommendation = 'rejected', 'REJECT', 'UNDER_REVIEW') = shadow_band
    ) AS same_decision
FROM ({{ canonical_decisions() }})
WHERE record_kind = 'automated'
  AND score IS NOT NULL
  AND shadow_score IS NOT NULL
  AND ifNull(shadow_error, '') = ''
  AND ifNull(shadow_model_version, '') != ''
GROUP BY decision_date, model_version, challenger_version
HAVING pairs >= 2
