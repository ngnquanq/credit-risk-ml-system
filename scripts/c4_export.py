#!/usr/bin/env python3
"""Validate and render the Structurizr C4 workspace with pinned container images."""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
C4 = ROOT / "docs/architecture/c4"
IMAGES = C4 / "docs/images"
STRUCTURIZR = "structurizr/structurizr@sha256:8aebde645a7cc8d3b9e1e774cd6d75a84ce45d74ae70eb783876182fe7db31a2"
PLANTUML = "plantuml/plantuml@sha256:2cf2f097652701319e29b9e6a809e68d4ddb06fbeeb696705c097da8fa6d0507"


def run(command: list[str], *, reject_errors: bool = False) -> str:
    result = subprocess.run(command, text=True, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    if result.stdout:
        print(result.stdout, end="")
    if result.returncode:
        raise SystemExit(result.returncode)
    if reject_errors and "ERROR" in result.stdout:
        raise SystemExit("Structurizr validation reported an ERROR")
    return result.stdout


def docker(*args: str) -> list[str]:
    platform = os.environ.get("C4_DOCKER_PLATFORM")
    command = ["docker", "run", "--rm"]
    if platform:
        command.extend(("--platform", platform))
    command.extend(args)
    return command


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true", help="fail if any exported SVG is stale")
    mode.add_argument("--write", action="store_true", help="regenerate docs/images/*.svg")
    args = parser.parse_args()

    run(
        docker("-v", f"{C4}:/usr/local/structurizr", STRUCTURIZR, "validate", "-w", "/usr/local/structurizr/workspace.dsl"),
        reject_errors=True,
    )

    with tempfile.TemporaryDirectory(prefix="c4-export-") as temp:
        output = Path(temp)
        # The official containers run as non-root and must create files in
        # this bind mount; TemporaryDirectory's default 0700 blocks that user.
        output.chmod(0o777)
        run(
            docker(
                "-v",
                f"{C4}:/usr/local/structurizr",
                "-v",
                f"{output}:/out",
                STRUCTURIZR,
                "export",
                "-w",
                "/usr/local/structurizr/workspace.dsl",
                "-f",
                "plantuml/structurizr",
                "-o",
                "/out",
            )
        )
        run(
            docker(
                "-e",
                "PLANTUML_LIMIT_SIZE=16384",
                "-v",
                f"{output}:/data",
                "-w",
                "/data",
                PLANTUML,
                "-tsvg",
                "-charset",
                "UTF-8",
                "*.puml",
            )
        )

        generated = {
            file.name.removeprefix("structurizr-"): file
            for file in output.glob("structurizr-*.svg")
            if not file.name.endswith("-key.svg")
        }
        if not generated:
            raise SystemExit("No SVGs were generated")
        existing = {file.name: file for file in IMAGES.glob("*.svg")}
        stale = sorted(name for name in generated if name not in existing or generated[name].read_bytes() != existing[name].read_bytes())
        extra = sorted(name for name in existing if name not in generated)

        if args.check:
            if stale or extra:
                if stale:
                    print("Missing or stale C4 SVGs:", *stale, sep="\n  ")
                if extra:
                    print("SVGs with no workspace view:", *extra, sep="\n  ")
                return 1
            print(f"C4 validation passed; {len(generated)} SVGs match the DSL.")
            return 0

        IMAGES.mkdir(parents=True, exist_ok=True)
        for name, source in generated.items():
            shutil.copyfile(source, IMAGES / name)
        for name in extra:
            (IMAGES / name).unlink()
        print(f"Wrote {len(generated)} C4 SVGs to {IMAGES}.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
