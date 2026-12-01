{{
  config(
    materialized='table',
    engine='MergeTree()',
    order_by='(decision_date, model_version, score_bin_order)',
    description='Daily distribution of automated scores over the development deciles of the model bundle (score_bins.json), with overrides per bin'
  )
}}

WITH edge_arrays AS (
    SELECT
        model_version,
        arraySort(groupArrayIf(assumeNotNull(upper), upper IS NOT NULL)) AS interior_edges
    FROM {{ source('model_monitoring', 'model_score_bin_edges') }} FINAL
    GROUP BY model_version
),
scored AS (
    SELECT
        s.decision_date AS decision_date,
        s.model_version AS model_version,
        s.recommendation AS recommendation,
        s.override_direction AS override_direction,
        if(empty(e.interior_edges), toUInt8(0), toUInt8(arrayCount(x -> x < s.score, e.interior_edges) + 1)) AS score_bin_order
    FROM ({{ automated_with_disposition() }}) AS s
    LEFT JOIN edge_arrays AS e ON s.model_version = e.model_version
    WHERE s.score IS NOT NULL
)
SELECT
    sc.decision_date AS decision_date,
    sc.model_version AS model_version,
    sc.score_bin_order AS score_bin_order,
    if(b.score_range = '', 'no baseline', b.score_range) AS score_range,
    count() AS applicants,
    countIf(sc.recommendation = 'approved') AS approved,
    countIf(sc.recommendation = 'manual_review') AS manual_review,
    countIf(sc.override_direction = 'low_side') AS low_side_overrides,
    countIf(sc.override_direction = 'high_side') AS high_side_overrides
FROM scored AS sc
LEFT JOIN (
    SELECT model_version, bin_order, score_range
    FROM {{ source('model_monitoring', 'model_score_bin_edges') }} FINAL
) AS b ON sc.model_version = b.model_version AND sc.score_bin_order = b.bin_order
GROUP BY sc.decision_date, sc.model_version, sc.score_bin_order, score_range
