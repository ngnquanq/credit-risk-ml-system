#!/usr/bin/env python3
"""Fail when a release overlay still carries a placeholder (all-zero) image digest."""
import re
import sys
from pathlib import Path

ZERO = re.compile(r"sha256:0{64}")


def placeholders(path: Path) -> list[int]:
    return [n for n, line in enumerate(path.read_text().splitlines(), 1) if ZERO.search(line.split("#", 1)[0])]


def main(argv: list[str]) -> int:
    root = Path(argv[1] if len(argv) > 1 else "platform/environments/uat/kustomization.yaml")
    lines = placeholders(root)
    if lines:
        print(f"{root}: placeholder image digest on line(s) {lines}; set the release candidate digests first", file=sys.stderr)
        return 1
    print(f"{root}: no placeholder digests")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
