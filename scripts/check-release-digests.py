#!/usr/bin/env python3
"""Fail when a release overlay does not pin every image by a real digest.

An image entry is refused when it has no digest, a malformed digest, the all-zero placeholder, or a mutable newTag.
"""
import re
import sys
from pathlib import Path

import yaml

ZERO = re.compile(r"sha256:0{64}")
DIGEST = re.compile(r"sha256:[0-9a-f]{64}")


def placeholders(path: Path) -> list[int]:
    return [n for n, line in enumerate(path.read_text().splitlines(), 1) if ZERO.search(line.split("#", 1)[0])]


def problems(path: Path) -> list[str]:
    found = [f"line {n}: placeholder digest" for n in placeholders(path)]
    document = yaml.safe_load(path.read_text()) or {}
    images = document.get("images", []) or []
    if not images:
        found.append("no images are pinned")
    for image in images:
        name = image.get("name", "?")
        digest = str(image.get("digest", ""))
        if not digest:
            found.append(f"{name}: no digest")
        elif not DIGEST.fullmatch(digest):
            found.append(f"{name}: malformed digest {digest!r}")
        if image.get("newTag"):
            found.append(f"{name}: mutable newTag {image['newTag']!r}")
    return found


def main(argv: list[str]) -> int:
    root = Path(argv[1] if len(argv) > 1 else "platform/environments/uat/kustomization.yaml")
    issues = problems(root)
    if issues:
        print(f"{root}: {'; '.join(issues)}; set the release candidate digests first", file=sys.stderr)
        return 1
    print(f"{root}: every image is pinned by digest")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
