{#
  One row per decision event from the allowlisted reporting feed (latest source record wins), reduced to the columns
  the dashboards need. application_ref is an opaque pairing key used only inside the marts to join an automated
  recommendation to its final human disposition; no mart selects it.
#}
{% macro canonical_decisions() %}
SELECT
    source_record_id,
    source_event_id,
    toDate(recorded_at) AS decision_date,
    record_kind,
    ifNull(recommendation, '') AS recommendation,
    ifNull(final_disposition, '') AS final_disposition,
    score,
    ifNull(model_version, 'unknown') AS model_version,
    ifNull(channel, 'unknown') AS channel,
    arrayDistinct(reason_code_list) AS reason_codes,
    ifNull(application_ref, '') AS application_ref,
    ifNull(bureau_segment, 'unknown') AS bureau_segment,  -- no_hit | thin | thick (ADR-0024); unknown before 017
    feature_coverage,
    shadow_model_version,  -- challenger scored in shadow on the same application (ADR-0018); never decides
    shadow_score,
    shadow_band,
    shadow_error
FROM (
    SELECT
        *,
        row_number() OVER (PARTITION BY source_event_id ORDER BY source_record_id DESC) AS event_rank
    FROM {{ source('decision_reporting', 'decision_reporting_feed') }} FINAL
)
WHERE event_rank = 1
{% endmacro %}

{#
  Automated recommendations joined to the final human disposition of the same application (when one exists).
  override_direction follows Siddiqi: low_side = the score said reject and a person approved (risk added),
  high_side = the score said approve and a person rejected. A manual_review referral resolved by a person is
  not an override.
#}
{% macro automated_with_disposition() %}
SELECT
    a.source_event_id AS source_event_id,
    a.decision_date AS decision_date,
    a.model_version AS model_version,
    a.channel AS channel,
    a.recommendation AS recommendation,
    a.score AS score,
    a.reason_codes AS reason_codes,
    f.final_disposition AS final_disposition,
    multiIf(
        a.recommendation = 'rejected' AND f.final_disposition = 'approved', 'low_side',
        a.recommendation = 'approved' AND f.final_disposition = 'rejected', 'high_side',
        'none'
    ) AS override_direction
FROM ({{ canonical_decisions() }}) AS a
LEFT JOIN (
    SELECT application_ref, argMax(final_disposition, source_record_id) AS final_disposition
    FROM ({{ canonical_decisions() }})
    WHERE record_kind = 'final_disposition' AND application_ref != ''
    GROUP BY application_ref
) AS f ON a.application_ref = f.application_ref AND a.application_ref != ''
WHERE a.record_kind = 'automated'
{% endmacro %}
