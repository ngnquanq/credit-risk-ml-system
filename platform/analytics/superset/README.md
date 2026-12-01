# Credit decisions in Superset

The management dashboard uses the staff portal's Inter typography, red status accent, white cards and neutral surfaces. It starts with an evidence note and presents daily counts and decision mix from the published ClickHouse reporting marts.

## Lab access

Run `bash platform/analytics/superset/start-lab.sh` on the lab host. It builds the pinned Superset image, initializes the lab metadata database and provisions the dashboard. ClickHouse supplies the two published reporting marts. A separate read-only PostgreSQL account reads the `reporting.submission_daily` view on ops-db. Keep both database port-forwards and the Superset listener on loopback.

```sh
ssh -N -L 18088:127.0.0.1:18088 laboratory
```

Open `http://localhost:18088/superset/dashboard/crs-credit-decisions/` and sign in as `crs-bi-admin`. The generated password is in the restricted `~/crs-logs/superset/credentials.env` file on the lab. Keep it outside Git and shared logs.

## Metric definitions

- **Applications submitted** counts application rows by UTC submission day from ops-db, with the latest submission time per day.
- **Status events** counts rows in the deduplicated application status timeline. One application can have multiple events.
- **Decision records** counts automated and final disposition evidence. Both can occur for one application.
- **Scored records** counts decision records that carry a score. Compare with decision records over the same population to assess score coverage.
- Both daily tables use UTC and reflect the most recent successful reporting refresh. This lab dashboard does not connect to raw events, identities, or feature vectors. Submission-cohort conversion, override rates, funding, and repayment metrics require additional joined and reconciled data.

The lab uses a loopback Docker service and SQLite for Superset metadata. A shared deployment needs its own persistent metadata database, managed credentials, TLS and role-based access.
