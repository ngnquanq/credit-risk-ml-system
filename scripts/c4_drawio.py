#!/usr/bin/env python3
"""Generate editable draw.io views from the checked Structurizr SVG exports."""
from pathlib import Path
import re
import xml.etree.ElementTree as ET

C4 = Path(__file__).resolve().parents[1] / "docs/architecture/c4"
SVG = "{http://www.w3.org/2000/svg}"
OUT = C4 / "editable"
NUMBER = re.compile(r"-?\d+(?:\.\d+)?")
CARD = "rounded=1;whiteSpace=wrap;html=0;fillColor=#eef5ff;strokeColor=#526b87;fontColor=#172d49;spacing=6;"


def text_lines(group):
    lines = {}
    for item in group.findall(f"{SVG}text"):
        lines.setdefault(item.get("y"), []).append(item.text or "")
    return "\n".join("".join(words).strip() for words in lines.values())


def geometry(group):
    for shape in group:
        if shape.tag == SVG + "rect":
            return tuple(float(shape.get(key, "0")) for key in ("x", "y", "width", "height"))
        if shape.tag in (SVG + "path", SVG + "polygon"):
            values = list(map(float, NUMBER.findall(shape.get("d", shape.get("points", "")))))
            if len(values) >= 4 and len(values) % 2 == 0:
                xs, ys = values[::2], values[1::2]
                return min(xs), min(ys), max(xs) - min(xs), max(ys) - min(ys)
    labels = group.findall(f"{SVG}text")
    if labels:
        xs = [float(item.get("x", "0")) for item in labels]
        ys = [float(item.get("y", "0")) for item in labels]
        ends = [x + float(item.get("textLength", "12")) for x, item in zip(xs, labels)]
        return min(xs) - 12, min(ys) - 27, max(ends) - min(xs) + 24, max(ys) - min(ys) + 42
    raise ValueError(f"Missing geometry for {group.get('id')}")


def box(root, key, label, shape, style):
    cell = ET.SubElement(root, "mxCell", id=key, value=label, style=style, vertex="1", parent="1")
    ET.SubElement(cell, "mxGeometry", {"as": "geometry", **dict(zip(
        ("x", "y", "width", "height"), (f"{v:g}" for v in shape)
    ))})


def convert(source):
    canvas = ET.parse(source).getroot()
    image, legend = canvas.findall(f"{SVG}svg")
    width, height = map(float, canvas.get("viewBox").split()[2:])
    file = ET.Element("mxfile", host="app.diagrams.net")
    page = ET.SubElement(file, "diagram", id=source.stem, name=source.stem)
    model = ET.SubElement(page, "mxGraphModel", page="1", pageWidth=str(int(width)), pageHeight=str(int(height)))
    root = ET.SubElement(model, "root")
    ET.SubElement(root, "mxCell", id="0")
    ET.SubElement(root, "mxCell", id="1", parent="0")
    groups = list(image.iter(f"{SVG}g"))
    nodes = {g.get("id"): g for g in groups if g.get("class") == "entity"}
    for group in groups:
        if group.get("class") == "cluster":
            box(root, group.get("id"), text_lines(group), geometry(group),
                "rounded=1;fillColor=none;strokeColor=#8da2bc;dashed=1;verticalAlign=top;spacingTop=5;")
    for key, group in nodes.items():
        label = text_lines(group)
        style = CARD
        if "[Person]" in label:
            style += "fillColor=#e7edf7;arcSize=35;"
        elif any(t in label.lower() for t in ("postgresql", "database", "redis", "clickhouse")):
            style += "fillColor=#e8f5ed;"
        box(root, key, label, geometry(group), style)
        for index, icon in enumerate(group.findall(f"{SVG}image")):
            data = icon.get("href", "").replace(";base64,", ",")
            if data.startswith("data:image/"):
                box(root, f"{key}-icon-{index}", "", tuple(
                    float(icon.get(a, "0")) for a in ("x", "y", "width", "height")
                ), f"shape=image;aspect=fixed;image={data};")
    for group in groups:
        if group.get("class") != "link":
            continue
        a, b = group.get("data-entity-1"), group.get("data-entity-2")
        if a not in nodes or b not in nodes:
            raise ValueError(f"Unresolved relationship {source.stem}: {a} -> {b}")
        cell = ET.SubElement(root, "mxCell", id=group.get("id"), value=text_lines(group),
            edge="1", parent="1", source=a, target=b,
            style="edgeStyle=orthogonalEdgeStyle;rounded=0;endArrow=block;strokeColor=#355779;"
                  "labelBackgroundColor=#ffffff;whiteSpace=wrap;html=0;")
        ET.SubElement(cell, "mxGeometry", {"as": "geometry", "relative": "1"})
    labels = [text_lines(g).replace("\n", " ") for g in legend.iter(f"{SVG}g") if g.get("class") == "entity"]
    box(root, "view-key", "Legend  •  " + "  |  ".join(filter(None, labels))
        + "  |  Arrow: labeled dependency or numbered runtime interaction",
        (12, float(legend.get("y")), max(340, width - 24), 52), CARD + "align=left;")
    ET.indent(file)
    ET.ElementTree(file).write(OUT / f"{source.stem}.drawio", encoding="utf-8", xml_declaration=True)


if __name__ == "__main__":
    OUT.mkdir(exist_ok=True)
    for source in sorted((C4 / "docs/images").glob("*.svg")):
        convert(source)
