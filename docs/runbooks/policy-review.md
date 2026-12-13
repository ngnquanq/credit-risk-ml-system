# Review credit decision cutoffs

The policy file in [contracts/policy](../../contracts/policy/credit_policy.yaml) records the version, effective date, sign-off and rationale. Baseline cutoffs are 0.25 for approval and 0.35 for rejection. Scores equal to either cutoff stay in review. The baseline requires risk-owner sign-off for a non-development rollout.

- **Monthly.** Review score-band counts, approval and referral rates, override direction and reason codes. Compare referral volume to staffing capacity.
- **Quarterly.** Review score PSI, feature CSI and decision-time feature coverage. Investigate a source defect before evaluating a policy change.
- **Annually or after a material change.** Compare proposed cutoffs against the champion's labelled holdout. Record approval rate, bad rate among approved cases, referral share, key segment results, and the staffing assumption.

Reporting publish writes the version, candidate grid and recommendation anchors to `model_monitoring.policy_versions`, `policy_strategy_curve` and `policy_recommendation`. Pass `--underwriter-capacity-per-day` and `--expected-daily-volume` to evaluate capacity. Holdout results describe the sample and should be presented with its population and limitations. Set the same `REPORTING_ENVIRONMENT` on the publisher and when provisioning Superset. Both default to `dev`. The active champion and the activation time come from scoring routing. Older routes can have an unknown activation time until the next champion switch.

**Prerequisite of the retraining evaluation.** When sustained score drift is found, the DAG `evaluate_credit_retraining` builds a policy review package from the latest `policy_strategy_curve` and `policy_recommendation` rows of the monitored model version. If reporting publish has not written those rows for that version, the task `policy_review_package` fails with "policy review package rejected" (an Airflow task failure), no package is stored, and the evaluation stops there. Run reporting publish for the version, then rerun the task. The package never changes a policy: its audit event records `policy_change: none`.

For a rollout, assign a new version and record the risk owner's sign-off and effective date in the file. Review the diff and run `make check-production-policy` before building the production image or deploying a revision. The check uses the scoring startup gate and fails for missing sign-off or a future effective date. Build scoring and reporting from the same revision, verify the policy version in decision metadata, and retain the prior image and policy for rollback.

KFP validation recorded before the outer holdout was introduced is tuning-exposed. Use fresh independent labelled data to regenerate evidence for an existing version before seeking approval or using its results for policy analysis. A rerun on the same previously exposed rows cannot make existing evidence independent.
