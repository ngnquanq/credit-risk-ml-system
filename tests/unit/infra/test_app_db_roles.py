"""The API and the decision recorder log in with their own roles, never as the database owner."""

from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[3]


def _env(path: str) -> dict:
    deployment = next(d for d in yaml.safe_load_all((ROOT / path).read_text()) if d and d["kind"] == "Deployment")
    return {e["name"]: e for e in deployment["spec"]["template"]["spec"]["containers"][0]["env"]}


def test_services_use_their_own_login_and_password_key():
    config = yaml.safe_load((ROOT / "services/loan-api/deploy/api/01-api-config.yaml").read_text())
    assert config["data"]["OPS_DB_USER"] == "crs_api"
    api = _env("services/loan-api/deploy/api/05-api.yaml")
    assert api["OPS_DB_PASSWORD"]["valueFrom"]["secretKeyRef"]["key"] == "API_DB_PASSWORD"
    recorder = _env("services/loan-api/deploy/decision-recorder/09-decision-recorder.yaml")
    assert recorder["OPS_DB_USER"]["value"] == "crs_recorder"
    assert recorder["OPS_DB_PASSWORD"]["valueFrom"]["secretKeyRef"]["key"] == "RECORDER_DB_PASSWORD"


def test_role_job_keeps_the_status_log_append_only_and_grants_no_ddl():
    job = (ROOT / "platform/storage/operational-db/app-roles-job.yaml").read_text()
    grants = [line.strip() for line in job.splitlines() if line.strip().startswith("GRANT")]
    log = [g for g in grants if "application_status_log " in g]
    assert log == ["GRANT SELECT, INSERT ON application_status_log TO crs_api, crs_recorder;",
                   "GRANT UPDATE (metadata) ON application_status_log TO crs_api;"]
    assert not any(word in g for g in grants for word in ("ALL PRIVILEGES", "CREATE", "TRUNCATE", "SUPERUSER"))
