-- BI: a read-only `reporting` schema for Superset. Owner-created views (they run with the owner's rights),
-- so the reader role needs no access to loan_applications, application_status_log or any applicant data.
-- No view exposes a name, citizen id, phone, address, birth date, gender, document id or application key.
-- Dates and hours are UTC. Idempotent; nothing is rewritten or deleted.

CREATE SCHEMA IF NOT EXISTS reporting;
REVOKE ALL ON SCHEMA reporting FROM PUBLIC;

-- Partial indexes for the decision views (about 10k applications is cheap either way; these keep it so).
CREATE INDEX IF NOT EXISTS idx_status_log_automated_at
    ON application_status_log(created_at) WHERE automated_decision;
CREATE INDEX IF NOT EXISTS idx_status_log_human_disposition
    ON application_status_log(sk_id_curr, created_at)
    WHERE status IN ('approved', 'rejected') AND automated_decision IS NOT TRUE;

-- Submissions per UTC hour, last 30 days.
CREATE OR REPLACE VIEW reporting.submission_hourly AS
SELECT date_trunc('hour', a.created_at AT TIME ZONE 'UTC') AT TIME ZONE 'UTC' AS submission_hour,
       a.channel::text AS channel,
       COALESCE(a.branch_id, 'unassigned')::text AS branch_id,
       count(*)::int AS submissions
FROM public.loan_applications AS a
WHERE a.created_at >= now() - interval '30 days'
GROUP BY 1, 2, 3;

CREATE OR REPLACE VIEW reporting.submission_daily AS
SELECT (a.created_at AT TIME ZONE 'UTC')::date AS submission_date,
       a.channel::text AS channel,
       COALESCE(a.branch_id, 'unassigned')::text AS branch_id,
       count(*)::int AS submissions,
       max(a.created_at) AS last_submission_at
FROM public.loan_applications AS a
GROUP BY 1, 2, 3;

-- Applications whose latest status is manual_review, by how long they have waited since they entered review.
-- The reason is read from the row that opened the review (what the review queue shows), because a later
-- score attached for the reviewer overwrites `reasons` with a marker.
CREATE OR REPLACE VIEW reporting.review_queue_now AS
WITH latest AS (
    SELECT DISTINCT ON (s.sk_id_curr) s.sk_id_curr, s.status
    FROM public.application_status_log AS s
    WHERE s.sk_id_curr IN (SELECT sk_id_curr FROM public.application_status_log WHERE status = 'manual_review')
    ORDER BY s.sk_id_curr, s.created_at DESC, s.id DESC
),
opened AS (
    SELECT DISTINCT ON (s.sk_id_curr)
           s.created_at AS since,
           COALESCE(NULLIF(s.metadata->'reasons'->>0, ''), 'unspecified') AS reason
    FROM public.application_status_log AS s
    JOIN latest AS l ON l.sk_id_curr = s.sk_id_curr AND l.status = 'manual_review'
    WHERE s.status = 'manual_review'
    ORDER BY s.sk_id_curr, s.created_at, s.id
),
aged AS (
    SELECT reason, extract(epoch FROM now() - since) AS wait_seconds FROM opened
)
SELECT CASE WHEN wait_seconds < 7200 THEN 'under_2h'
            WHEN wait_seconds < 28800 THEN '2h_8h'
            WHEN wait_seconds < 86400 THEN '8h_24h'
            ELSE 'over_24h' END AS age_bucket,
       CASE WHEN wait_seconds < 7200 THEN 1
            WHEN wait_seconds < 28800 THEN 2
            WHEN wait_seconds < 86400 THEN 3
            ELSE 4 END AS bucket_order,
       count(*)::int AS applications,
       max(wait_seconds)::bigint AS oldest_wait_seconds,
       reason::text AS reason
FROM aged
GROUP BY 1, 2, 5;

-- Seconds from submission to the first decision, per lane. Automated: the application's one automated decision.
-- Manual: the reviewer's approved/rejected row (so it includes the time spent in the queue). Targets: 10 s, 8 h.
CREATE OR REPLACE VIEW reporting.time_to_decision_daily AS
WITH decided AS (
    SELECT 'automated'::text AS lane, s.sk_id_curr, s.created_at AS decided_at
    FROM public.application_status_log AS s
    WHERE s.automated_decision
    UNION ALL
    SELECT 'manual', h.sk_id_curr, h.created_at
    FROM (
        SELECT DISTINCT ON (s.sk_id_curr) s.sk_id_curr, s.created_at
        FROM public.application_status_log AS s
        WHERE s.status IN ('approved', 'rejected')
          AND s.automated_decision IS NOT TRUE
          AND s.created_by <> 'decision-recorder'
        ORDER BY s.sk_id_curr, s.created_at, s.id
    ) AS h
),
timed AS (
    SELECT d.lane,
           (d.decided_at AT TIME ZONE 'UTC')::date AS decision_date,
           greatest(extract(epoch FROM d.decided_at - a.created_at), 0) AS seconds,
           CASE d.lane WHEN 'automated' THEN 10 ELSE 28800 END AS target_seconds
    FROM decided AS d
    JOIN public.loan_applications AS a ON a.sk_id_curr = d.sk_id_curr
)
SELECT decision_date,
       lane,
       count(*)::int AS decided,
       round((percentile_cont(0.5)  WITHIN GROUP (ORDER BY seconds))::numeric, 3) AS p50_seconds,
       round((percentile_cont(0.9)  WITHIN GROUP (ORDER BY seconds))::numeric, 3) AS p90_seconds,
       round((percentile_cont(0.99) WITHIN GROUP (ORDER BY seconds))::numeric, 3) AS p99_seconds,
       (count(*) FILTER (WHERE seconds > target_seconds))::int AS over_target,
       max(target_seconds)::int AS target_seconds
FROM timed
GROUP BY decision_date, lane;

-- Automated decisions per UTC day of the decision. approved + rejected + manual_review = decided;
-- automated = straight-through (approved or rejected without a human); scoring_unavailable is the part of
-- manual_review that has no score; errors = applications with an `error` status that day (not in decided).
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
                           AND e.reason IN ('scoring_unavailable', 'dead_letter')))::int AS scoring_unavailable,
       (count(DISTINCT e.sk_id_curr) FILTER (WHERE NOT e.is_decision))::int AS errors
FROM events AS e
JOIN public.loan_applications AS a ON a.sk_id_curr = e.sk_id_curr
GROUP BY e.decision_date, a.channel, COALESCE(a.branch_id, 'unassigned');

-- One row per source: the newest record the reporting views can see.
CREATE OR REPLACE VIEW reporting.freshness AS
SELECT 'submissions'::text AS source, max(created_at) AS as_of FROM public.loan_applications
UNION ALL
SELECT 'status_log', max(created_at) FROM public.application_status_log
UNION ALL
SELECT 'automated_decisions', max(created_at) FROM public.application_status_log WHERE automated_decision;

-- Read-only login role for Superset. The password is set outside the migration (never stored in git).
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = 'crs_superset_reader') THEN
        CREATE ROLE crs_superset_reader LOGIN;
    END IF;
END $$;
ALTER ROLE crs_superset_reader SET default_transaction_read_only = on;
DO $$
BEGIN
    EXECUTE format('GRANT CONNECT ON DATABASE %I TO crs_superset_reader', current_database());
END $$;
GRANT USAGE ON SCHEMA reporting TO crs_superset_reader;
GRANT SELECT ON reporting.submission_hourly, reporting.submission_daily, reporting.review_queue_now,
                reporting.time_to_decision_daily, reporting.decision_outcomes_daily, reporting.freshness
    TO crs_superset_reader;

COMMENT ON SCHEMA reporting IS 'Aggregated, PII-free views for BI (Superset); read through crs_superset_reader only.';
