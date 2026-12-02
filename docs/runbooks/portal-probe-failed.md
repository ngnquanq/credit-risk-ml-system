# Portal probe failed or late

**Notice.** `CreditPortalProbeLate` (first visible decision took over 15 seconds) or `CreditPortalProbeSubmitFailed` (the synthetic browser journey did not get a submission accepted).

**What already happens.** Nothing automatic. The probe is one synthetic sample per run, so one failure is a hint, not an outage.

**Do.**
1. Read the probe stage in the Pushgateway labels (`crs_portal_probe_*`) or re-run: `node portals/probes/applicant-latency.cjs` (see [credit-risk signals](credit-risk-signals.md)).
2. Submit failed: check portal sign-in and the direct upload, then [API 5xx burn](api-5xx-burn.md) and [Keycloak down](keycloak-down.md).
3. Decision late: [decision latency burn](decision-latency-burn.md).
4. Filter the probe application ID in Kibana (**Credit risk · application and trace**).

**Confirm.** A repeat probe passes within 15 seconds.
