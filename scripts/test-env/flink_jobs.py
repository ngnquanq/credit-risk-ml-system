"""Verify the two reference Flink jobs by name using the selected kubeconfig."""
import argparse
import json
import subprocess
import time

JOB_NAMES = {
    "cdc-application-etl": "insert-into_default_catalog.default_database.application_features",
    "bureau-aggregation-etl": "insert-into_default_catalog.default_database.external_features",
}


def missing_jobs(jobs, target="eks-oss"):
    running = {job["name"] for job in jobs if job["state"] == "RUNNING"}
    if target == "aws-managed":
        return {name for name in JOB_NAMES if f"{name}-aws-managed" not in running}
    return {name for name, legacy_name in JOB_NAMES.items() if not {name, legacy_name} & running}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--wait", type=int, default=0, help="seconds to wait for both jobs")
    parser.add_argument("--target", choices=("eks-oss", "aws-managed"), default="eks-oss")
    args = parser.parse_args()
    deadline = time.monotonic() + args.wait
    missing = set(JOB_NAMES)
    unreachable = False
    while True:
        try:
            result = subprocess.run(
                ["kubectl", "-n", "data-services", "exec", "deploy/flink-jobmanager", "--", "python3", "-c",
                 "from urllib.request import urlopen; print(urlopen('http://localhost:8081/jobs/overview', timeout=5).read().decode())"],
                check=True, capture_output=True, text=True, timeout=15,
            )
            unreachable = False
            missing = missing_jobs(json.loads(result.stdout)["jobs"], args.target)
            if not missing:
                print("Both Flink jobs are RUNNING.")
                return 0
        except (subprocess.SubprocessError, ValueError, KeyError):
            unreachable = True
            missing = set(JOB_NAMES)
        if time.monotonic() >= deadline:
            if unreachable:
                print("Flink JobManager is unreachable; the job state is unknown (check deploy/flink-jobmanager).")
                return 2
            print(f"Flink jobs not verified RUNNING: {', '.join(sorted(missing))}")
            return 1
        time.sleep(min(5, max(0, deadline - time.monotonic())))


if __name__ == "__main__":
    raise SystemExit(main())
