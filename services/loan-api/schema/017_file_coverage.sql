-- Decision file rules (ADR-0024): how complete the model inputs were and what bureau file the applicant has.
-- decision_reporting_feed gains three trailing columns (existing columns keep position and meaning; codes and numbers only):
--   bureau_segment    no_hit | thin | thick, from the automated decision's metadata (anything else is dropped)
--   feature_coverage  share of model inputs that had a value at scoring, a number between 0 and 1 (text, like approve_below)
--   missing_groups    feature groups with no value at all (bureau, external_scores, ...), validated as short lower-case codes
-- Rows written before scoring recorded these have NULL / an empty array. CREATE OR REPLACE VIEW may only append columns.
CREATE OR REPLACE VIEW decision_reporting_feed AS
SELECT
    l.id AS source_record_id,
    COALESCE(l.event_id, 'legacy:' || l.id::text) AS source_event_id,
    l.sk_id_curr AS application_key,
    l.created_at AS recorded_at,
    l.created_by AS recorded_by,
    l.automated_decision,
    CASE
        WHEN l.automated_decision IS TRUE THEN 'automated'
        WHEN l.status IN ('approved', 'rejected') THEN 'final_disposition'
        ELSE 'other'
    END AS record_kind,
    CASE WHEN l.automated_decision IS TRUE THEN l.status END AS recommendation,
    CASE WHEN l.automated_decision IS NOT TRUE AND l.status IN ('approved', 'rejected') THEN l.status END
        AS final_disposition,
    m->>'band' AS band,
    COALESCE(m->>'score', m->>'probability') AS score,
    m->'reason_codes' AS reason_codes,
    m->'reasons' AS reasons,
    m->>'model' AS model_name,
    m->>'model_version' AS model_version,
    m->>'feature_set_sha256' AS feature_set_sha256,
    m->>'policy_version' AS policy_version,
    m->>'threshold' AS threshold,
    m->>'score_orientation' AS score_orientation,
    m->>'rollout_assignment' AS rollout_assignment,
    m->>'decided_at' AS model_decided_at,
    m->'shadow'->>'version' AS shadow_model_version,
    m->'shadow'->>'probability' AS shadow_score,
    m->'shadow'->>'band' AS shadow_band,
    m->'shadow'->>'threshold' AS shadow_threshold,
    m->'shadow'->>'score_orientation' AS shadow_score_orientation,
    m->'shadow'->'reason_codes' AS shadow_reason_codes,
    m->'shadow'->>'error' AS shadow_error,
    m->>'reviewer' AS reviewer,
    m->>'reason_code' AS final_reason_code,
    CASE
        WHEN l.event_id IS NULL AND l.metadata IS NULL THEN 'missing'
        WHEN m ? 'model_version' OR m ? 'reason_codes' OR m ? 'reasons' THEN 'available'
        ELSE 'partial'
    END AS evidence_status,
    CASE
        WHEN l.automated_decision IS TRUE THEN
            ARRAY(SELECT c FROM jsonb_array_elements_text(
                      CASE WHEN jsonb_typeof(m->'reason_codes') = 'array' THEN m->'reason_codes' ELSE '[]'::jsonb END) AS t(c)
                  WHERE c ~ '^[A-Za-z0-9_.:-]{1,64}$')
        WHEN l.status IN ('approved', 'rejected') AND m->>'reason_code' ~ '^[A-Za-z0-9_.:-]{1,64}$'
            THEN ARRAY[m->>'reason_code']
        ELSE ARRAY[]::text[]
    END AS reason_code_list,
    CASE WHEN l.automated_decision IS TRUE AND jsonb_typeof(m->'reasons') = 'array'
              AND m->'reasons'->>0 ~ '^[A-Za-z0-9_.:-]{1,64}$'
         THEN m->'reasons'->>0 END AS primary_reason,
    a.channel::text AS channel,
    md5(a.public_id::text) AS application_ref,
    CASE WHEN l.automated_decision IS TRUE AND jsonb_typeof(m->'bands') = 'object'
              AND m->'bands'->>'approve_below' ~ '^[0-9]+(\.[0-9]+)?([eE][-+]?[0-9]+)?$'
         THEN m->'bands'->>'approve_below' END AS approve_below,
    CASE WHEN l.automated_decision IS TRUE AND jsonb_typeof(m->'bands') = 'object'
              AND m->'bands'->>'reject_above' ~ '^[0-9]+(\.[0-9]+)?([eE][-+]?[0-9]+)?$'
         THEN m->'bands'->>'reject_above' END AS reject_above,
    CASE WHEN l.automated_decision IS TRUE AND m->>'bureau_segment' IN ('no_hit', 'thin', 'thick')
         THEN m->>'bureau_segment' END AS bureau_segment,
    CASE WHEN l.automated_decision IS TRUE
              AND m->>'feature_coverage' ~ '^(0(\.[0-9]+)?|1(\.0+)?)$'
         THEN m->>'feature_coverage' END AS feature_coverage,
    CASE WHEN l.automated_decision IS TRUE AND jsonb_typeof(m->'missing_groups') = 'array' THEN
            ARRAY(SELECT c FROM jsonb_array_elements_text(m->'missing_groups') AS t(c)
                  WHERE c ~ '^[a-z][a-z0-9_]{0,31}$')
    END AS missing_groups
FROM application_status_log AS l
JOIN loan_applications AS a ON a.sk_id_curr = l.sk_id_curr
CROSS JOIN LATERAL (SELECT COALESCE(l.metadata, '{}'::jsonb) AS m) AS evidence
WHERE l.automated_decision IS TRUE
   OR (l.status IN ('approved', 'rejected') AND l.created_by <> 'decision-recorder');

COMMENT ON VIEW decision_reporting_feed IS
    'Reporting-safe source feed over automated recommendations and final human dispositions; raw features, applicant identifiers and free text excluded; reason codes validated as codes; application_ref is an opaque pairing key; approve_below and reject_above are the policy bands of an automated decision; bureau_segment, feature_coverage and missing_groups describe the file the decision was made on.';
