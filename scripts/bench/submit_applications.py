#!/usr/bin/env python3
"""Submit N self-service applications through the Loan API and record the wall-clock time of each response.

Lab use. Reuses the helpers of scripts/e2e/api_flow.py. Environment as there: TOKEN, API_URL, UPLOAD_BASE.
Prints one JSON line per application: {"id", "submit_response_epoch", "submit_ms"}.
The matching decision rows are read afterwards from Postgres (scripts/bench/e2e_breakdown.sh).

  TOKEN=$(cat ~/.crs-token) API_URL=http://127.0.0.1:18000 UPLOAD_BASE=http://127.0.0.1:19000 \
    python3 scripts/bench/submit_applications.py 20 2
"""
import json
import os
import secrets
import sys
import time

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "e2e"))
import api_flow as flow  # noqa: E402


def one() -> dict:
    ids = {}
    for slot, ctype in ((2, "image/jpeg"), (15, "image/png"), (3, "application/pdf")):
        status, policy = flow.presign(slot, ctype)
        assert status == 200, f"presign {status}"
        assert flow.upload(policy, flow.random_document(), ctype) in (200, 201, 204)
        ids[f"document_id_{slot}"] = policy["document_id"]
    application = {
        "birth_date": "1990-05-15", "amt_income_total": 180000000, "amt_credit": 40000000,
        "name_income_type": "Working", "name_education_type": "Higher education",
        "name_family_status": "Married", "name_housing_type": "House / apartment", "bureau_consent": True,
        "applicant": {"full_name": "Bench Applicant " + secrets.token_hex(2),
                      "citizen_id": "0" + "".join(secrets.choice("0123456789") for _ in range(11)),
                      "phone": "09" + "".join(secrets.choice("0123456789") for _ in range(8))},
        "document_ids": ids,
    }
    t0 = time.perf_counter()
    status, body = flow.call("POST", "/api/v1/applications", application)
    ms = (time.perf_counter() - t0) * 1000
    epoch = time.time()
    assert status == 201, f"submit {status}"
    return {"id": body["id"], "submit_response_epoch": epoch, "submit_ms": round(ms, 1)}


if __name__ == "__main__":
    n = int(sys.argv[1]) if len(sys.argv) > 1 else 20
    gap = float(sys.argv[2]) if len(sys.argv) > 2 else 2.0
    for _ in range(n):
        print(json.dumps(one()), flush=True)
        time.sleep(gap)
