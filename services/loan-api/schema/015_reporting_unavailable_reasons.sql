-- BI: count every "no score" review as scoring unavailable. The scoring engine writes `model_unavailable`
-- when no model version can be loaded; 012 only counted `scoring_unavailable` and `dead_letter`, so the
-- operations dashboard showed 0% while the model was down. Same columns, same grants (CREATE OR REPLACE).
CREATE OR REPLACE VIEW reporting.decision_outcomes_daily AS
WITH events AS (
    SELECT (s.created_at AT TIME ZONE 'UTC')::date AS decision_date,
           s.sk_id_curr,
           s.status,
           s.metadata->'reasons'->>0 AS reason,
           true AS is_decision
    FROM public.application_status_log AS s
    WHERE s.automated_decision
    UNION ALL
    SELECT (s.created_at AT TIME ZONE 'UTC')::date, s.sk_id_curr, 'error', NULL, false
    FROM public.application_status_log AS s
    WHERE s.status = 'error'
)
SELECT e.decision_date,
       a.channel::text AS channel,
       COALESCE(a.branch_id, 'unassigned')::text AS branch_id,
       (count(*) FILTER (WHERE e.is_decision))::int AS decided,
       (count(*) FILTER (WHERE e.is_decision AND e.status IN ('approved', 'rejected')))::int AS automated,
       (count(*) FILTER (WHERE e.is_decision AND e.status = 'approved'))::int AS approved,
       (count(*) FILTER (WHERE e.is_decision AND e.status = 'rejected'))::int AS rejected,
       (count(*) FILTER (WHERE e.is_decision AND e.status = 'manual_review'))::int AS manual_review,
       (count(*) FILTER (WHERE e.is_decision AND e.status = 'manual_review'
                           AND e.reason IN ('scoring_unavailable', 'model_unavailable', 'dead_letter')))::int AS scoring_unavailable,
       (count(DISTINCT e.sk_id_curr) FILTER (WHERE NOT e.is_decision))::int AS errors
FROM events AS e
JOIN public.loan_applications AS a ON a.sk_id_curr = e.sk_id_curr
GROUP BY e.decision_date, a.channel, COALESCE(a.branch_id, 'unassigned');
