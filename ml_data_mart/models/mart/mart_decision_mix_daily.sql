{{
  config(
    materialized='table',
    engine='MergeTree()',
    order_by='(decision_date, model_version, channel)',
    description='Daily automated decision mix by model version and channel; aggregate only'
  )
}}

SELECT
    decision_date,
    model_version,
    channel,
    count() AS decided,
    countIf(recommendation = 'approved') AS approved,
    countIf(recommendation = 'rejected') AS rejected,
    countIf(recommendation = 'manual_review') AS manual_review
FROM ({{ canonical_decisions() }})
WHERE record_kind = 'automated'
GROUP BY decision_date, model_version, channel
