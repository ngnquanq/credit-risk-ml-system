# Feature coverage drop

**Notice.** `FeatureCoverageDrop` (more than 2 model inputs missing per decided request on average, from `scoring_feature_missing_total`) or `FeatureReadinessTimeouts` (applications timed out waiting for features and went to manual review with reason `features_incomplete`).

**What already happens.** Missing inputs are imputed by the model preprocessing or the application goes to manual review. Scores on incomplete inputs are less reliable.

**Do.**
1. Group by feature: `topk(10, sum by (feature) (increase(scoring_feature_missing_total[1h])))`. One feature or one source usually explains it.
2. Check that source's consumer and Flink job (`kubectl -n data-services get pods`, consumer lag panel). Do not restart or resubmit Flink jobs without the data owner.
3. Check the online store: Feast/Redis ready, materialisation recent.
4. For readiness timeouts, count the affected applications and tell credit operations; the review queue grows.

**Confirm.** The missing-per-request ratio is back under 2 and the timeout topic stops growing.
