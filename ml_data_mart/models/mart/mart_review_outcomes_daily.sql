{{
  config(
    materialized='table',
    engine='MergeTree()',
    order_by='(decision_date, model_version, channel, model_lean, final_disposition)',
    description='Daily human decisions on referrals (manual_review) against the side the model leaned to; aggregate only'
  )
}}

{#
  model_lean: approve when the score is below the midpoint of the policy bands (approve_below, reject_above), reject at
  or above it, unscored when there is no score or no bands. A score_orientation of higher_is_safer or higher_is_better
  flips the comparison; any other value, including none (what scoring writes today), means higher is riskier.
  The same rule is in migration 016 (reporting.override_log) and scripts/lab/simulate_reviews.py.
  Referrals and human decisions are paired by application_ref, which is never selected.
#}
WITH canonical AS (
    SELECT *
    FROM (
        SELECT
            *,
            row_number() OVER (PARTITION BY source_event_id ORDER BY source_record_id DESC) AS event_rank
        FROM {{ source('decision_reporting', 'decision_reporting_feed') }} FINAL
    )
    WHERE event_rank = 1
),
referrals AS (
    SELECT
        application_ref,
        argMax(ifNull(model_version, 'unknown'), source_record_id) AS model_version,
        argMax(ifNull(channel, 'unknown'), source_record_id) AS channel,
        argMax(score, source_record_id) AS score,
        argMax(approve_below, source_record_id) AS approve_below,
        argMax(reject_above, source_record_id) AS reject_above,
        argMax(ifNull(score_orientation, ''), source_record_id) AS score_orientation
    FROM canonical
    WHERE record_kind = 'automated'
      AND recommendation = 'manual_review'
      AND ifNull(application_ref, '') != ''
    GROUP BY application_ref
),
human AS (
    SELECT
        application_ref,
        argMax(ifNull(final_disposition, ''), source_record_id) AS decided_as,
        argMax(ifNull(toDate(recorded_at, 'UTC'), toDate(0)), source_record_id) AS decision_date,
        argMax(arrayElement(reason_code_list, 1), source_record_id) AS reason_code
    FROM canonical
    WHERE record_kind = 'final_disposition'
      AND final_disposition IN ('approved', 'rejected')
      AND ifNull(application_ref, '') != ''
    GROUP BY application_ref
),
paired AS (
    SELECT
        h.decision_date AS decision_date,
        r.model_version AS model_version,
        r.channel AS channel,
        multiIf(
            r.score IS NULL OR r.approve_below IS NULL OR r.reject_above IS NULL, 'unscored',
            (r.score < (r.approve_below + r.reject_above) / 2) != (r.score_orientation IN ('higher_is_safer', 'higher_is_better')), 'approve',
            'reject'
        ) AS model_lean,
        h.decided_as AS final_disposition,
        h.reason_code AS reason_code
    FROM referrals AS r
    INNER JOIN human AS h ON r.application_ref = h.application_ref
)
SELECT
    decision_date,
    model_version,
    channel,
    model_lean,
    final_disposition,
    count() AS applications,
    topKIf(1)(reason_code, reason_code != '')[1] AS top_reason_code
FROM paired
GROUP BY decision_date, model_version, channel, model_lean, final_disposition
