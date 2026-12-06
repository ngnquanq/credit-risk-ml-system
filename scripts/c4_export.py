#!/usr/bin/env python3
"""Validate and render the Structurizr C4 workspace with pinned container images."""

from __future__ import annotations

import argparse
import base64
import re
import os
import shutil
import subprocess
import tempfile
import xml.etree.ElementTree as ET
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



SVG = "http://www.w3.org/2000/svg"
ICONS = C4 / "presentation/icons"

TECHNOLOGY_ICONS = (
    (r"\b(?:postgresql|postgres)\b", "postgresql.svg"),
    (r"\b(?:kafka|msk)\b", "apachekafka.svg"),
    (r"\bflink\b", "apacheflink.svg"),
    (r"\bfastapi\b", "fastapi.svg"),
    (r"\bclickhouse\b", "clickhouse.svg"),
    (r"\bfeast\b", "feast.png"),
    (r"\bredis\b", "redis.svg"),
    (r"\btriton\b", "nvidia.svg"),
    (r"\bkeycloak\b", "keycloak.svg"),
    (r"\bmlflow\b", "mlflow.svg"),
    (r"\bairflow\b", "apacheairflow.svg"),
    (r"\bsuperset\b", "apachesuperset.svg"),
    (r"\bprometheus\b", "prometheus.svg"),
    (r"\bgrafana\b", "grafana.svg"),
    (r"\bkubernetes\b", "kubernetes.svg"),
)


def decorate_entities(image: ET.Element) -> None:
    """Place badges in the empty margin of compatible technology boxes."""
    for entity in image.findall(f".//{{{SVG}}}g[@class='entity']"):
        box = entity.find(f"{{{SVG}}}rect")
        labels = entity.findall(f"{{{SVG}}}text")
        if box is None or not labels:
            continue
        technology = " ".join(
            "".join(label.itertext()) for label in labels
        ).split("]", 1)[0].lower()
        icon = next(
            (name for pattern, name in TECHNOLOGY_ICONS if re.search(pattern, technology)), None
        )
        if icon is None:
            continue
        x, y = (float(box.get(axis, "0")) for axis in ("x", "y"))
        first_line = float(labels[0].get("y", "0"))
        margin = min(
            (float(label.get("x", "0")) - x for label in labels
             if abs(float(label.get("y", "0")) - first_line) < 15),
            default=0,
        )
        size = min(20, int(margin) - 10)
        if size < 12 or y + size + 6 >= first_line + 4:
            continue
        mime = "image/png" if icon.endswith(".png") else "image/svg+xml"
        data = base64.b64encode((ICONS / icon).read_bytes()).decode("ascii")
        badge = ET.SubElement(entity, f"{{{SVG}}}image", {
            "x": f"{x + 6:g}", "y": f"{y + 6:g}",
            "width": str(size), "height": str(size),
            "href": f"data:{mime};base64,{data}",
        })
        ET.SubElement(badge, f"{{{SVG}}}title").text = icon.rsplit(".", 1)[0]


def embed_legend(diagram: Path, legend: Path) -> None:
    """Place the generated Structurizr key beneath its diagram."""
    namespace = "http://www.w3.org/2000/svg"
    ET.register_namespace("", namespace)
    ET.register_namespace("xlink", "http://www.w3.org/1999/xlink")
    image = ET.parse(diagram).getroot()
    decorate_entities(image)
    key = ET.parse(legend).getroot()
    _, _, width, height = map(float, image.attrib["viewBox"].split())
    _, _, key_width, key_height = map(float, key.attrib["viewBox"].split())
    canvas_width = max(width, key_width)
    canvas_height = height + key_height + 24
    canvas = ET.Element(f"{{{namespace}}}svg", {
        "width": f"{canvas_width:g}",
        "height": f"{canvas_height:g}",
        "viewBox": f"0 0 {canvas_width:g} {canvas_height:g}",
        "role": "img",
    })
    ET.SubElement(canvas, f"{{{namespace}}}title").text = diagram.stem.removeprefix("structurizr-") + " with legend"
    for part, w, h, y in ((image, width, height, 0), (key, key_width, key_height, height + 24)):
        part.set("width", f"{w:g}")
        part.set("height", f"{h:g}")
        part.set("y", f"{y:g}")
        canvas.append(part)
    ET.ElementTree(canvas).write(diagram, encoding="utf-8")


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
        for source in generated.values():
            embed_legend(source, source.with_name(source.stem + "-key.svg"))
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
