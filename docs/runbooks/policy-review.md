# Review credit decision cutoffs

The policy file in [contracts/policy](../../contracts/policy/credit_policy.yaml) records the version, effective date, sign-off and rationale. Baseline cutoffs are 0.25 for approval and 0.35 for rejection. Scores equal to either cutoff stay in review. The baseline requires risk-owner sign-off for a non-development rollout.

- **Monthly.** Review score-band counts, approval and referral rates, override direction and reason codes. Compare referral volume to staffing capacity.
- **Quarterly.** Review score PSI, feature CSI and decision-time feature coverage. Investigate a source defect before evaluating a policy change.
- **Annually or after a material change.** Compare proposed cutoffs against the champion's labelled holdout. Record approval rate, bad rate among approved cases, referral share, key segment results, and the staffing assumption.

Reporting publish writes the version, candidate grid and recommendation anchors to `model_monitoring.policy_versions`, `policy_strategy_curve` and `policy_recommendation`. Pass `--underwriter-capacity-per-day` and `--expected-daily-volume` to evaluate capacity. Holdout results describe the sample and should be presented with its population and limitations.

For a rollout, assign a new version and record the risk owner's sign-off and effective date in the file. Review the diff, build scoring and reporting from the same revision, verify the policy version in decision metadata, and retain the prior image and policy for rollback.
