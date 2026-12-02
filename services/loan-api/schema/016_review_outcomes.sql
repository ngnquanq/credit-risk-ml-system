-- BI: how underwriters decide referrals relative to the model's lean.
-- Automated recommendations rarely get reversed (nobody can reverse an approve or reject), so Siddiqi overrides are
-- almost always 0. The meaningful measure is a referral (manual_review) decided against the side the score leaned to.
--   lean = approve when the score is below the midpoint of the policy bands (approve_below, reject_above), reject at or
--          above it, unscored when there is no score or no bands. A score_orientation of higher_is_safer or
--          higher_is_better flips the comparison; anything else, including no value (what scoring writes today), means
--          higher is riskier (probability of default).
-- 1. decision_reporting_feed gains two trailing columns (existing columns keep position and meaning; codes and numbers only):
--      approve_below, reject_above  the policy bands the decision was made with, from the decision metadata
-- 2. reporting.override_log gains a trailing column kind and lists human decisions on referrals that went against the lean.
--      kind = low_side_override | high_side_override | approved_against_lean | rejected_against_lean
--    public_id stays the only identifier, as in 014. CREATE OR REPLACE VIEW may only append columns.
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
         THEN m->'bands'->>'reject_above' END AS reject_above
FROM application_status_log AS l
JOIN loan_applications AS a ON a.sk_id_curr = l.sk_id_curr
CROSS JOIN LATERAL (SELECT COALESCE(l.metadata, '{}'::jsonb) AS m) AS evidence
WHERE l.automated_decision IS TRUE
   OR (l.status IN ('approved', 'rejected') AND l.created_by <> 'decision-recorder');

COMMENT ON VIEW decision_reporting_feed IS
    'Reporting-safe source feed over automated recommendations and final human dispositions; raw features, applicant identifiers and free text excluded; reason codes validated as codes; application_ref is an opaque pairing key; approve_below and reject_above are the policy bands of an automated decision.';

CREATE OR REPLACE VIEW reporting.override_log AS
WITH auto AS (
    SELECT DISTINCT ON (s.sk_id_curr)
           s.sk_id_curr, s.status AS recommendation,
           CASE WHEN COALESCE(s.metadata->>'score', s.metadata->>'probability') ~ '^-?[0-9]+(\.[0-9]+)?([eE][-+]?[0-9]+)?$'
                THEN COALESCE(s.metadata->>'score', s.metadata->>'probability')::double precision END AS score,
           CASE WHEN jsonb_typeof(s.metadata->'bands') = 'object'
                     AND s.metadata->'bands'->>'approve_below' ~ '^[0-9]+(\.[0-9]+)?([eE][-+]?[0-9]+)?$'
                THEN (s.metadata->'bands'->>'approve_below')::double precision END AS approve_below,
           CASE WHEN jsonb_typeof(s.metadata->'bands') = 'object'
                     AND s.metadata->'bands'->>'reject_above' ~ '^[0-9]+(\.[0-9]+)?([eE][-+]?[0-9]+)?$'
                THEN (s.metadata->'bands'->>'reject_above')::double precision END AS reject_above,
           COALESCE(s.metadata->>'score_orientation' IN ('higher_is_safer', 'higher_is_better'), false) AS inverted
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
),
paired AS (
    SELECT h.sk_id_curr, h.decided_at, h.final_disposition, h.reason_code, u.recommendation,
           CASE WHEN u.score IS NULL OR u.approve_below IS NULL OR u.reject_above IS NULL THEN 'unscored'
                WHEN (u.score < (u.approve_below + u.reject_above) / 2) <> u.inverted THEN 'approve'
                ELSE 'reject' END AS model_lean
    FROM human AS h
    JOIN auto AS u ON u.sk_id_curr = h.sk_id_curr
)
SELECT p.decided_at AS decided_at,
       a.public_id AS public_id,
       CASE WHEN p.recommendation = 'rejected' AND p.final_disposition = 'approved' THEN 'low_side'
            WHEN p.recommendation = 'approved' AND p.final_disposition = 'rejected' THEN 'high_side' END
           AS override_direction,
       p.recommendation AS recommendation,
       p.final_disposition AS final_disposition,
       p.reason_code AS reason_code,
       'underwriter'::text AS decided_by_role,
       CASE WHEN p.recommendation = 'rejected' AND p.final_disposition = 'approved' THEN 'low_side_override'
            WHEN p.recommendation = 'approved' AND p.final_disposition = 'rejected' THEN 'high_side_override'
            WHEN p.recommendation = 'manual_review' AND p.model_lean = 'reject' AND p.final_disposition = 'approved'
                THEN 'approved_against_lean'
            WHEN p.recommendation = 'manual_review' AND p.model_lean = 'approve' AND p.final_disposition = 'rejected'
                THEN 'rejected_against_lean' END AS kind
FROM paired AS p
JOIN public.loan_applications AS a ON a.sk_id_curr = p.sk_id_curr
WHERE (p.recommendation = 'rejected' AND p.final_disposition = 'approved')
   OR (p.recommendation = 'approved' AND p.final_disposition = 'rejected')
   OR (p.recommendation = 'manual_review' AND p.model_lean = 'reject' AND p.final_disposition = 'approved')
   OR (p.recommendation = 'manual_review' AND p.model_lean = 'approve' AND p.final_disposition = 'rejected');

COMMENT ON VIEW reporting.override_log IS
    'Governance override log: model recommendation against the person''s disposition, plus referrals decided against the side the score leaned to (kind). Codes and role only; only underwriters can record a review decision (authz policy), so the role is constant.';

GRANT SELECT ON reporting.override_log TO crs_superset_reader;
