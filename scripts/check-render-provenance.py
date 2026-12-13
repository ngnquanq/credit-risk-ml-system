#!/usr/bin/env python3
"""Refuse an apply when a render directory was produced for another target, environment or object store."""
import argparse
import json
import re
import sys
from pathlib import Path


def check(render_dir: Path, rendered_for: str, env: str, object_store: str) -> list[str]:
    path = render_dir / "provenance.json"
    if not path.is_file():
        return [f"{path} is missing: render this target again"]
    try:
        found = json.loads(path.read_text())
    except ValueError:
        return [f"{path} is not valid JSON: render this target again"]
    expected = {"rendered_for": rendered_for, "env": env, "object_store": object_store}
    problems = [f"{path}: {key} is {found.get(key)!r}, this apply needs {value!r}; render this target again"
                for key, value in expected.items() if found.get(key) != value]
    if not re.fullmatch(r"[0-9a-f]{64}", str(found.get("terraform_outputs_sha256", ""))):
        problems.append(f"{path}: terraform_outputs_sha256 is missing or malformed; render this target again")
    return problems


def check_same_outputs(first: Path, second: Path) -> list[str]:
    """Two render directories of one apply must come from the same Terraform outputs."""
    digests = []
    for directory in (first, second):
        try:
            digests.append(json.loads((directory / "provenance.json").read_text()).get("terraform_outputs_sha256"))
        except (OSError, ValueError):
            return []  # the per-directory check reports the unreadable file
    if digests[0] != digests[1]:
        return [f"{first} and {second} were rendered from different Terraform outputs; render this target again"]
    return []


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("render_dir", type=Path)
    parser.add_argument("--target", choices=("eks-oss", "aws-managed"), required=True)
    parser.add_argument("--env", choices=("test", "prod"), required=True)
    parser.add_argument("--object-store", choices=("minio", "s3"), required=True)
    parser.add_argument("--same-outputs-as", type=Path, help="A second render directory that must carry the same terraform_outputs_sha256")
    args = parser.parse_args(argv)
    problems = check(args.render_dir, args.target, args.env, args.object_store)
    if args.same_outputs_as:
        problems += check_same_outputs(args.render_dir, args.same_outputs_as)
    for problem in problems:
        print(problem, file=sys.stderr)
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
