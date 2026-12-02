-- BI: pair an automated recommendation with its human disposition without exposing identifiers.
-- Appends two columns to decision_reporting_feed (existing columns keep position and meaning):
--   channel          staff | self, from loan_applications
--   application_ref  md5 of the application's public id: an opaque pairing key, never sk_id_curr or public_id itself
-- Adds reporting.override_log for the governance override log (public_id is allowed there and only there).
-- low_side = the model recommended reject and a person approved; high_side = the model recommended approve and a
-- person rejected (Siddiqi). Codes and roles only: no reviewer name or sub, no free text.
-- CREATE OR REPLACE VIEW may only append columns.
--   reason_code_list  automated rows: the model reason codes; final dispositions: the reviewer's reason code.
--   primary_reason    automated rows: the first policy reason (score_band, features_incomplete, scoring_unavailable).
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
    md5(a.public_id::text) AS application_ref
FROM application_status_log AS l
JOIN loan_applications AS a ON a.sk_id_curr = l.sk_id_curr
CROSS JOIN LATERAL (SELECT COALESCE(l.metadata, '{}'::jsonb) AS m) AS evidence
WHERE l.automated_decision IS TRUE
   OR (l.status IN ('approved', 'rejected') AND l.created_by <> 'decision-recorder');


COMMENT ON VIEW decision_reporting_feed IS
    'Reporting-safe source feed over automated recommendations and final human dispositions; raw features, applicant identifiers and free text excluded; reason codes validated as codes; application_ref is an opaque pairing key.';

CREATE OR REPLACE VIEW reporting.override_log AS
WITH auto AS (
    SELECT DISTINCT ON (s.sk_id_curr) s.sk_id_curr, s.status AS recommendation
    FROM public.application_status_log AS s
    WHERE s.automated_decision IS TRUE
    ORDER BY s.sk_id_curr, s.created_at DESC, s.id DESC
),
human AS (
    SELECT DISTINCT ON (s.sk_id_curr)
           s.sk_id_curr, s.created_at AS decided_at, s.status AS final_disposition,
           CASE WHEN s.metadata->>'reason_code' ~ '^[A-Za-z0-9_.:-]{1,64}$' THEN s.metadata->>'reason_code' END
               AS reason_code
    FROM public.application_status_log AS s
    WHERE s.status IN ('approved', 'rejected')
      AND s.automated_decision IS NOT TRUE
      AND s.created_by <> 'decision-recorder'
    ORDER BY s.sk_id_curr, s.created_at DESC, s.id DESC
)
SELECT h.decided_at AS decided_at,
       a.public_id AS public_id,
       CASE WHEN u.recommendation = 'rejected' AND h.final_disposition = 'approved' THEN 'low_side'
            WHEN u.recommendation = 'approved' AND h.final_disposition = 'rejected' THEN 'high_side' END
           AS override_direction,
       u.recommendation AS recommendation,
       h.final_disposition AS final_disposition,
       h.reason_code AS reason_code,
       'underwriter'::text AS decided_by_role
FROM human AS h
JOIN auto AS u ON u.sk_id_curr = h.sk_id_curr
JOIN public.loan_applications AS a ON a.sk_id_curr = h.sk_id_curr
WHERE (u.recommendation = 'rejected' AND h.final_disposition = 'approved')
   OR (u.recommendation = 'approved' AND h.final_disposition = 'rejected');

COMMENT ON VIEW reporting.override_log IS
    'Governance override log: model recommendation against the person''s disposition. Codes and role only; only underwriters can record a review decision (authz policy), so the role is constant.';

GRANT SELECT ON reporting.override_log TO crs_superset_reader;
