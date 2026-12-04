"""Publish controlled monitoring reports (a JSON list in PAYLOAD_PATH) for one model version, for the lab drill only.

They go under REPORT_PREFIX/<sha256(model_version)[:24]>/ (the layout the retraining DAG reads), which for the drill is a
separate subtree (model-monitoring/reports/drill) selected with MODEL_MONITORING_REPORT_PREFIX, so real evidence is untouched.
Every report carries controlled_test_data=true. Env: PAYLOAD_PATH, BUCKET, S3_ENDPOINT, REPORT_PREFIX, REPORT_MODEL_VERSION.
"""
import hashlib
import json
import os

import boto3


def keys_for(prefix: str, model_version: str, reports: list[dict]) -> list[tuple[str, dict]]:
    root = f"{prefix.strip('/')}/{hashlib.sha256(model_version.encode()).hexdigest()[:24]}"
    out = []
    for report in reports:
        if report.get("model_version") != model_version or report.get("controlled_test_data") is not True:
            raise ValueError("every report must be for the model version and marked controlled_test_data")
        stamp = report["window"]["to"].replace("-", "").replace(":", "").split(".")[0].split("+")[0] + "Z"
        out.append((f"{root}/{stamp}.json", report))
    return out


def main() -> None:
    reports = json.load(open(os.environ["PAYLOAD_PATH"]))
    client = boto3.client("s3", endpoint_url=os.environ["S3_ENDPOINT"])
    for key, report in keys_for(os.environ["REPORT_PREFIX"], os.environ["REPORT_MODEL_VERSION"], reports):
        client.put_object(Bucket=os.environ["BUCKET"], Key=key, Body=json.dumps(report, sort_keys=True).encode())
        print(json.dumps({"published_report": key}))


if __name__ == "__main__":
    main()
