{{
  config(
    materialized='table',
    engine='MergeTree()',
    order_by='(recorded_date, record_kind)',
    description='Daily aggregate decision evidence from the allowlisted reporting feed; no application keys, actors, reviewers, or reason payloads'
  )
}}

WITH canonical_records AS (
    SELECT
        source_record_id,
        source_event_id,
        toDate(recorded_at) AS recorded_date,
        record_kind,
        recommendation,
        final_disposition,
        band,
        score,
        model_name,
        model_version,
        feature_set_sha256,
        policy_version,
        threshold,
        score_orientation,
        rollout_assignment,
        shadow_model_version,
        shadow_score,
        shadow_band,
        shadow_threshold,
        shadow_score_orientation,
        shadow_error,
        evidence_status,
        row_number() OVER (
            PARTITION BY source_event_id
            ORDER BY source_record_id DESC
        ) AS event_rank
    FROM {{ source('decision_reporting', 'decision_reporting_feed') }} FINAL
)
SELECT
    recorded_date,
    record_kind,
    recommendation,
    final_disposition,
    band,
    model_name,
    model_version,
    feature_set_sha256,
    policy_version,
    score_orientation,
    rollout_assignment,
    shadow_model_version,
    shadow_band,
    shadow_score_orientation,
    evidence_status,
    count() AS decision_record_count,
    countIf(score IS NOT NULL) AS scored_record_count,
    avg(score) AS mean_score,
    quantileTDigest(0.5)(score) AS median_score,
    quantileTDigest(0.95)(score) AS p95_score,
    avg(threshold) AS mean_threshold,
    countIf(shadow_score IS NOT NULL) AS shadow_scored_record_count,
    avg(shadow_score) AS mean_shadow_score,
    avg(shadow_threshold) AS mean_shadow_threshold,
    countIf(shadow_error IS NOT NULL) AS shadow_error_count,
    countIf(source_event_id LIKE 'legacy:%') AS legacy_record_count
FROM canonical_records
WHERE event_rank = 1
GROUP BY
    recorded_date,
    record_kind,
    recommendation,
    final_disposition,
    band,
    model_name,
    model_version,
    feature_set_sha256,
    policy_version,
    score_orientation,
    rollout_assignment,
    shadow_model_version,
    shadow_band,
    shadow_score_orientation,
    evidence_status
