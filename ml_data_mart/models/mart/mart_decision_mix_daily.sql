{{
  config(
    materialized='table',
    engine='MergeTree()',
    order_by='(decision_date, model_version, channel, bureau_segment)',
    description='Daily automated decision mix by model version, channel and bureau segment; aggregate only'
  )
}}

SELECT
    decision_date,
    model_version,
    channel,
    bureau_segment,
    count() AS decided,
    countIf(recommendation = 'approved') AS approved,
    countIf(recommendation = 'rejected') AS rejected,
    countIf(recommendation = 'manual_review') AS manual_review,
    countIf(feature_coverage IS NOT NULL) AS with_coverage,
    sumIf(ifNull(feature_coverage, 0), feature_coverage IS NOT NULL) AS coverage_sum
FROM ({{ canonical_decisions() }})
WHERE record_kind = 'automated'
GROUP BY decision_date, model_version, channel, bureau_segment
