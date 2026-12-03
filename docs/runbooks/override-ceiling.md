# Override ceiling breach

**Notice.** `OverrideCeilingBreach`: low-side overrides (underwriter approves what the model leaned to reject) exceed 5 percent of automated rejections for a model version, with at least 20 rejections. The 5 percent ceiling is the Siddiqi policy value used by the reporting thresholds.

**What already happens.** Overrides are recorded with a reason code and audited; the decision itself is a legitimate human act.

**Do.**
1. Open the BI override views (override log, review outcomes against the model's lean). Split by underwriter, channel and reason code.
2. One underwriter or one reason dominates: raise with the credit operations lead for review. Do not change the reviewer's access from here.
3. Spread across everyone: the model may be mis-ranking a segment. Hand the segment to the model owner with the score band and reason codes, see [score PSI breach](score-psi-breach.md).

**Confirm.** The next monitoring report is under 5 percent, or the owner records why the level is accepted.
