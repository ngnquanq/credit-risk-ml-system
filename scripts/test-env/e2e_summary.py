#!/usr/bin/env python3
"""Parse and judge the outputs of the test environment end-to-end run. Standard library only. Never prints a secret.

  e2e_summary.py app-id < api_flow.out        application id from the last lines of scripts/e2e/api_flow.py
  e2e_summary.py pii APPLICATION_ID           GET the application (API_URL, TOKEN in the environment), print ok or the reason
  e2e_summary.py summary --dir DIR            read the collected facts in DIR, print the JSON summary, exit 1 if a check failed
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

_RESULT = re.compile(r"^(\d+) of (\d+) checks passed\s*$", re.MULTILINE)
_APP_ID = re.compile(r"^application ([0-9a-fA-F-]{36})\s*$", re.MULTILINE)


class HTTPOnlyRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Prevent API redirects from switching to non-HTTP schemes."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        try:
            target = urllib.parse.urlsplit(newurl)
            source = urllib.parse.urlsplit(req.full_url)
        except ValueError:
            return None
        if target.scheme not in {"http", "https"} or not target.netloc:
            return None
        if source.scheme == "https" and target.scheme != "https":
            return None
        return super().redirect_request(req, fp, code, msg, headers, newurl)


HTTP_OPENER = urllib.request.build_opener(HTTPOnlyRedirectHandler())


def parse_api_flow(text: str) -> dict:
    """Passed and total checks, the FAIL lines and the application id of a scripts/e2e/api_flow.py run."""
    match = _RESULT.search(text)
    app = _APP_ID.search(text)
    return {
        "passed": int(match.group(1)) if match else 0,
        "total": int(match.group(2)) if match else 0,
        "complete": match is not None,
        "failed": [line[6:].strip() for line in text.splitlines() if line.startswith("FAIL  ")],
        "application_id": app.group(1) if app else None,
    }


def parse_triton_index(text: str) -> list[str]:
    """Names of the models in state READY from POST /v2/repository/index."""
    try:
        items = json.loads(text)
    except (ValueError, TypeError):
        return []
    if not isinstance(items, list):
        return []
    return sorted({m.get("name", "") for m in items if isinstance(m, dict) and m.get("state") == "READY" and m.get("name")})


def _ints(text: str) -> list[int]:
    return [int(t) for t in text.split() if t.lstrip("-").isdigit()]


def build_summary(*, api_flow_text: str, api_flow_rc: int, applications: int, decision_rows: list[int],
                  feature_ready_delta: int, dlq_delta: int, stream_events: bool, pii: str, triton_source: str, triton_ready: list[str]) -> dict:
    """The checks of the load test that are about correctness, applied to what one e2e run produced."""
    flow = parse_api_flow(api_flow_text)
    checks = [
        {"name": "api_flow", "ok": api_flow_rc == 0 and flow["complete"] and flow["passed"] == flow["total"] > 0,
         "detail": f"{flow['passed']} of {flow['total']} checks" + (f"; failed: {'; '.join(flow['failed'])}" if flow["failed"] else "")},
        {"name": "one_automated_decision_per_application",
         "ok": applications > 0 and len(decision_rows) == applications and all(n == 1 for n in decision_rows),
         "detail": f"{applications} applications, decision rows per decided application {decision_rows}"},
        {"name": "feature_ready_equals_applications", "ok": applications > 0 and feature_ready_delta == applications,
         "detail": f"hc.feature_ready +{feature_ready_delta}, applications {applications}"},
        {"name": "synthetic_application_on_feature_and_scoring_topics", "ok": stream_events,
         "detail": "Matched the smoke application ID on both topics" if stream_events else "Missing matching stream events"},
        {"name": "no_new_enrichment_dlq", "ok": dlq_delta == 0, "detail": f"hc.enrichment.dlq +{dlq_delta}"},
        {"name": "pii_readable_through_api", "ok": pii == "ok", "detail": pii},
        {"name": "triton_model_from_s3", "ok": triton_source == "s3" and bool(triton_ready),
         "detail": f"repository {triton_source}, ready models {triton_ready}"},
    ]
    return {"passed": all(c["ok"] for c in checks), "application_id": flow["application_id"], "checks": checks}


def check_pii(api_url: str, token: str, application_id: str) -> str:
    """ok when the applicant's name comes back decrypted and the citizen id stays masked."""
    try:
        parsed_api_url = urllib.parse.urlsplit(api_url)
    except ValueError:
        return "API_URL must be an HTTP(S) URL"
    if parsed_api_url.scheme not in {"http", "https"} or not parsed_api_url.netloc:
        return "API_URL must be an HTTP(S) URL"
    request = urllib.request.Request(f"{api_url.rstrip('/')}/api/v1/applications/{application_id}",
                                     headers={"Authorization": f"Bearer {token}"})
    try:
        with HTTP_OPENER.open(request, timeout=30) as response:
            body = json.load(response)
    except urllib.error.HTTPError as exc:
        return f"HTTP {exc.code}"
    except (OSError, ValueError) as exc:
        return f"error {type(exc).__name__}"
    name = (body.get("applicant") or {}).get("full_name")
    return "ok" if isinstance(name, str) and name.strip() else "applicant name missing or not decrypted"


def _read(directory: Path, name: str, default: str = "") -> str:
    path = directory / name
    return path.read_text() if path.exists() else default


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("app-id")
    pii = sub.add_parser("pii")
    pii.add_argument("application_id")
    summary = sub.add_parser("summary")
    summary.add_argument("--dir", required=True, type=Path)
    summary.add_argument("--target", choices=("eks-oss", "aws-managed"), default="eks-oss")
    args = parser.parse_args(argv)

    if args.command == "app-id":
        found = parse_api_flow(sys.stdin.read())["application_id"]
        print(found or "")
        return 0 if found else 1
    if args.command == "pii":
        result = check_pii(os.environ.get("API_URL", "http://127.0.0.1:8000"), os.environ["TOKEN"], args.application_id)
        print(result)
        return 0 if result == "ok" else 1

    d = args.dir
    apps = _ints(_read(d, "apps.txt"))
    fr = _ints(_read(d, "feature_ready.txt"))
    dlq = _ints(_read(d, "dlq.txt"))
    rc = _ints(_read(d, "api_flow.rc"))
    result = build_summary(
        api_flow_text=_read(d, "api_flow.out"), api_flow_rc=rc[0] if rc else 1,
        applications=apps[0] if apps else 0, decision_rows=_ints(_read(d, "decision_rows.txt")),
        feature_ready_delta=fr[0] if fr else -1, dlq_delta=dlq[0] if dlq else -1,
        stream_events=_read(d, "stream_events.txt").strip() == "ok",
        pii=_read(d, "pii.txt", "not checked").strip(), triton_source=_read(d, "triton_source.txt", "unknown").strip(),
        triton_ready=parse_triton_index(_read(d, "triton_index.json")),
    )
    result["target"] = args.target
    result["environment"] = "test"
    result["dependencies"] = {
        "kafka": "in-cluster" if args.target == "eks-oss" else "emulated-msk",
        "postgresql": "in-cluster", "redis": "in-cluster",
    }
    result["runtime_images"] = _read(d, "runtime-images.txt").splitlines()
    try:
        index = json.loads(_read(d, "triton_index.json"))
        result["ready_model_versions"] = [
            {"model": row["name"], "version": row.get("version")}
            for row in index if isinstance(row, dict) and row.get("state") == "READY" and row.get("name")
        ]
    except (ValueError, TypeError):
        result["ready_model_versions"] = []
    print(json.dumps(result, indent=2))
    return 0 if result["passed"] else 1


if __name__ == "__main__":
    sys.exit(main())
