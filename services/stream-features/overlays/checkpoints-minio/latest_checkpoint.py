#!/usr/bin/env python3
"""Print the newest retained Flink checkpoint of one job, for ``flink run -s``. Standard library only.

    latest_checkpoint.py <job name>

Looks in ``s3://<bucket>/checkpoints/<job name>/<job id>/chk-N/_metadata`` on an S3 compatible store (in-cluster MinIO)
and prints ``s3://<bucket>/checkpoints/<job name>/<job id>/chk-N`` for the most recently written one; prints nothing when
there is none (a first start). A directory without ``_metadata`` is an unfinished checkpoint and is skipped.
Settings: FLINK_STATE_ENDPOINT (http://host:port), FLINK_STATE_BUCKET, FLINK_CHECKPOINT_DIR (its path part is the prefix),
AWS_ACCESS_KEY_ID, AWS_SECRET_ACCESS_KEY, AWS_REGION (default us-east-1). Nothing secret is printed.
"""

import datetime
import hashlib
import hmac
import os
import re
import sys
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

METADATA = re.compile(r"^(?P<dir>.+/chk-(?P<n>\d+))/_metadata$")
S3_NS = "{http://s3.amazonaws.com/doc/2006-03-01/}"


def _hmac(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode(), hashlib.sha256).digest()


def sign(method: str, host: str, path: str, query: str, headers: dict, payload_hash: str, region: str,
         access_key: str, secret_key: str, amz_date: str, service: str = "s3") -> str:
    """AWS Signature Version 4 Authorization header value; ``headers`` are the headers to sign (lower-case names)."""
    names = sorted(headers)
    canonical_headers = "".join(f"{n}:{headers[n].strip()}\n" for n in names)
    signed = ";".join(names)
    canonical = "\n".join([method, path, query, canonical_headers, signed, payload_hash])
    scope = f"{amz_date[:8]}/{region}/{service}/aws4_request"
    to_sign = "\n".join(["AWS4-HMAC-SHA256", amz_date, scope, hashlib.sha256(canonical.encode()).hexdigest()])
    key = _hmac(_hmac(_hmac(_hmac(("AWS4" + secret_key).encode(), amz_date[:8]), region), service), "aws4_request")
    signature = hmac.new(key, to_sign.encode(), hashlib.sha256).hexdigest()
    return f"AWS4-HMAC-SHA256 Credential={access_key}/{scope}, SignedHeaders={signed}, Signature={signature}"


def parse_listing(xml_text: str) -> tuple:
    """(entries, next token) of a ListObjectsV2 answer; entries are (key, last_modified)."""
    # The text is the answer of our own signed request to the in-cluster MinIO, never user input.
    root = ET.fromstring(xml_text)  # nosec B314
    entries = []
    for item in root.iter(f"{S3_NS}Contents"):
        entries.append((item.findtext(f"{S3_NS}Key"), item.findtext(f"{S3_NS}LastModified") or ""))
    token = root.findtext(f"{S3_NS}NextContinuationToken") if root.findtext(f"{S3_NS}IsTruncated") == "true" else None
    return entries, token


def newest(entries) -> str:
    """The checkpoint directory (key without ``/_metadata``) written last; the highest chk-N breaks a tie."""
    best = None
    for key, modified in entries:
        match = METADATA.match(key)
        if match:
            rank = (modified, int(match.group("n")))
            if best is None or rank > best[0]:
                best = (rank, match.group("dir"))
    return best[1] if best else ""


def _list(endpoint: str, bucket: str, prefix: str, region: str, access_key: str, secret_key: str):
    parsed = urllib.parse.urlparse(endpoint)
    if parsed.scheme not in ("http", "https"):
        raise ValueError("FLINK_STATE_ENDPOINT must be an http(s) URL")
    token = None
    while True:
        params = {"list-type": "2", "prefix": prefix}
        if token:
            params["continuation-token"] = token
        query = urllib.parse.urlencode(sorted(params.items()), quote_via=urllib.parse.quote, safe="")
        now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%SZ")
        payload = hashlib.sha256(b"").hexdigest()
        headers = {"host": parsed.netloc, "x-amz-content-sha256": payload, "x-amz-date": now}
        auth = sign("GET", parsed.netloc, f"/{bucket}", query, headers, payload, region, access_key, secret_key, now)
        request = urllib.request.Request(f"{endpoint.rstrip('/')}/{bucket}?{query}",
                                         headers={"x-amz-content-sha256": payload, "x-amz-date": now, "Authorization": auth})
        with urllib.request.urlopen(request, timeout=20) as response:  # nosec B310 - scheme checked above
            entries, token = parse_listing(response.read().decode())
        yield from entries
        if not token:
            return


def main(argv, env=os.environ) -> int:
    if len(argv) != 2:
        print("usage: latest_checkpoint.py <job name>", file=sys.stderr)
        return 2
    base = urllib.parse.urlparse(env["FLINK_CHECKPOINT_DIR"])  # s3://flink-state/checkpoints
    bucket, prefix = base.netloc, f"{base.path.strip('/')}/{argv[1]}/"
    entries = _list(env["FLINK_STATE_ENDPOINT"], bucket, prefix, env.get("AWS_REGION", "us-east-1"),
                    env["AWS_ACCESS_KEY_ID"], env["AWS_SECRET_ACCESS_KEY"])
    found = newest(entries)
    if found:
        print(f"s3://{bucket}/{found}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
