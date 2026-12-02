BEGIN;
-- An application can have only one recorded override, including across concurrent API workers.
CREATE UNIQUE INDEX IF NOT EXISTS uq_application_status_override
    ON public.application_status_log (sk_id_curr)
    WHERE metadata->>'kind' = 'override';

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
           s.metadata->>'kind' AS human_kind,
           CASE WHEN s.metadata->>'reason_code' ~ '^[A-Za-z0-9_.:-]{1,64}$' THEN s.metadata->>'reason_code' END
               AS reason_code
    FROM public.application_status_log AS s
    WHERE s.status IN ('approved', 'rejected')
      AND s.automated_decision IS NOT TRUE
      AND s.created_by <> 'decision-recorder'
    ORDER BY s.sk_id_curr, s.created_at DESC, s.id DESC
),
paired AS (
    SELECT h.sk_id_curr, h.decided_at, h.final_disposition, h.reason_code, h.human_kind, u.recommendation,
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
       CASE WHEN p.human_kind = 'override' THEN 'senior_underwriter'
            ELSE 'underwriter' END AS decided_by_role,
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
COMMIT;
