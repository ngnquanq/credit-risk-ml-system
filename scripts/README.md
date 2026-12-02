# Scripts

Everything here is for development, a lab cluster or a developer's laptop. **None of it ships to production.**

| Folder | Purpose |
|---|---|
| `local/` | Run the stack on one machine (compose, seed data) |
| `e2e/` | End-to-end checks against a running API (`api_flow.py`: applicant flow with documents) |
| `lab/` | Set up a throwaway lab cluster for those checks (CA trust and a test user with a token, migrations, `hostpath_ownership.sh` to give fresh Minikube hostpath volumes to their non-root pods; `simulate_reviews.py` signs in to Keycloak as a throwaway underwriter (`--setup`, `--teardown`, OTP from a mode-600 file) and decides referrals with and against the model's lean) |
| `bench/` | Load generation: `loadtest_open_loop.py` sends applications at a fixed arrival rate; `--sample application_train.csv` builds each from a random Kaggle row (units as the API takes them), `--bursts/--burst-seconds/--gap-seconds` spread a run over time |
| `parity/` | Compare feature code paths on a running cluster (`make k8s-parity-bureau`) |
| `chaos/`, `uat/` | Failure and acceptance drills |

The root `.dockerignore` excludes `scripts/` from every image built from the repository root, and
`tests/unit/infra/test_dev_scripts_not_shipped.py` fails if a Dockerfile copies from here or the exclusion is removed.
