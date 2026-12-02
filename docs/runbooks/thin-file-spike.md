# Thin-file share spike

**Notice.** `ThinFileShareSpike`: more than 30 percent of the last hour's decisions carry reason `thin_file` (at least 50 decisions). The rule reads `crs_decisions_total{reason="thin_file"}`, which is not yet emitted; it is silent until the bureau-seam work adds the counter.

**What already happens.** Thin-file applicants are referred to manual review with the reason; nobody is auto-approved on a missing bureau record.

**Do.**
1. Check the bureau feed first: is the bureau consumer lagging or erroring, did the bureau lookup start returning empty? A feed fault looks exactly like a thin-file wave.
2. Check the applicant mix: a campaign or channel change brings genuinely thin applicants. Compare against the channel split in BI.
3. If the feed is at fault, fix it and tell credit operations how many referrals are avoidable. If the mix changed, tell the model owner (it moves PSI too, see [score PSI breach](score-psi-breach.md)).

**Confirm.** The hourly thin-file share returns under 30 percent or the new mix is recorded as expected.
