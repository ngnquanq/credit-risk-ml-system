"""Apply the checkpoint infrastructure, then submit both Flink jobs."""
import argparse
import subprocess

import yaml

SUBMIT_JOBS = {"flink-submit-pii", "flink-submit-bureau"}


def prepare_manifests(manifests, cold_start_mode):
    infrastructure = []
    jobs = []
    for resource in yaml.safe_load_all(manifests):
        if not resource:
            continue
        name = resource["metadata"]["name"]
        if resource["kind"] == "Job" and name in SUBMIT_JOBS:
            jobs.append(resource)
        else:
            if resource["kind"] == "ConfigMap" and name == "flink-config":
                resource["data"]["FLINK_SCAN_STARTUP_MODE"] = cold_start_mode
            infrastructure.append(resource)
    if {job["metadata"]["name"] for job in jobs} != SUBMIT_JOBS:
        raise ValueError("The checkpoint overlay must contain both Flink submission Jobs")
    return infrastructure, jobs


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("overlay")
    parser.add_argument("cold_start_mode", choices=("earliest-offset", "latest-offset"))
    args = parser.parse_args()

    rendered = subprocess.check_output(
        ["kubectl", "kustomize", "--load-restrictor", "LoadRestrictionsNone", args.overlay], text=True,
    )
    infrastructure, jobs = prepare_manifests(rendered, args.cold_start_mode)
    kubectl = ["kubectl", "-n", "data-services"]
    subprocess.run([*kubectl, "apply", "-f", "-"], input=yaml.safe_dump_all(infrastructure), text=True, check=True)
    for name in ("flink-state-minio", "flink-jobmanager", "flink-taskmanager"):
        subprocess.run([*kubectl, "rollout", "status", f"deployment/{name}", "--timeout=300s"], check=True)
    subprocess.run([*kubectl, "delete", "job", *sorted(SUBMIT_JOBS), "--ignore-not-found"], check=True)
    subprocess.run([*kubectl, "apply", "-f", "-"], input=yaml.safe_dump_all(jobs), text=True, check=True)


if __name__ == "__main__":
    main()
