{{
  config(
    materialized='table',
    engine='MergeTree()',
    order_by='(status_date, status)',
    description='Daily application status event counts; excludes applicant IDs and event metadata'
  )
}}

WITH canonical_events AS (
    SELECT
        id,
        event_id,
        sk_id_curr,
        status,
        created_at,
        row_number() OVER (
            PARTITION BY ifNull(event_id, concat('legacy:', toString(id)))
            ORDER BY id DESC
        ) AS event_rank
    FROM {{ source('operational_status_history', 'application_status_log') }} FINAL
),
daily_status AS (
    SELECT
        toDate(created_at) AS status_date,
        status,
        count() AS status_event_count,
        uniqExact(sk_id_curr) AS applications_affected,
        countIf(event_id IS NOT NULL) AS event_id_present_count
    FROM canonical_events
    WHERE event_rank = 1
    GROUP BY status_date, status
)
SELECT
    status_date,
    status,
    status_event_count,
    applications_affected,
    event_id_present_count
FROM daily_status
