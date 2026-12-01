#!/usr/bin/env python3
"""Generate or validate immutable UTC+Git-SHA tags for the dbt image."""

from __future__ import annotations

import argparse
import re
import subprocess
from datetime import datetime, timezone

TAG_PATTERN = re.compile(r"^\d{8}T\d{6}Z-[0-9a-f]{40}$")


def release_tag() -> str:
    commit = subprocess.run(
        ["git", "rev-parse", "HEAD"], check=True, capture_output=True, text=True
    ).stdout.strip()
    if not re.fullmatch(r"[0-9a-f]{40}", commit):
        raise ValueError("could not resolve a full Git commit SHA")
    dirty = subprocess.run(
        ["git", "status", "--porcelain", "--untracked-files=all"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout
    if dirty:
        raise ValueError("release builds require a clean worktree so the SHA identifies the image source")
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    return f"{timestamp}-{commit}"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("tag", nargs="?", help="validate an existing release tag")
    args = parser.parse_args()
    if args.tag:
        if not TAG_PATTERN.fullmatch(args.tag):
            parser.error("tag must have form YYYYMMDDTHHMMSSZ-<40 character lowercase Git SHA>")
        print(args.tag)
    else:
        try:
            print(release_tag())
        except (subprocess.CalledProcessError, ValueError) as exc:
            parser.error(str(exc))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
