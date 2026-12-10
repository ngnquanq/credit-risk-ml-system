#!/usr/bin/env python3
"""Apply native draw.io C4 metadata and AWS stencils to architecture views."""
from argparse import ArgumentParser
from pathlib import Path
import re
import xml.etree.ElementTree as ET

AWS = {
    "Amazon EKS": "eks",
    "Amazon RDS PostgreSQL": "rds",
    "Amazon MSK": "managed_streaming_for_kafka",
    "Amazon ElastiCache Redis": "elasticache",
    "Amazon S3": "s3",
    "AWS KMS": "key_management_service",
    "AWS Secrets Manager": "secrets_manager",
    "Amazon ECR": "ecr",
}
C4_TYPE = re.compile(r"\[(Person|Software System|Container|Component|Deployment Node)(?:[^\]]*)\]")
# Styles from the bundled C4 palette in draw.io Desktop 32.8.0.
C4_STYLES = {'person': 'html=1;fontSize=11;dashed=0;whiteSpace=wrap;fillColor=#083F75;strokeColor=#06315C;fontColor=#ffffff;shape=mxgraph.c4.person2;align=center;metaEdit=1;points=[[0.5,0,0],[1,0.5,0],[1,0.75,0],[0.75,1,0],[0.5,1,0],[0.25,1,0],[0,0.75,0],[0,0.5,0]];resizable=0;', 'software system': 'rounded=1;whiteSpace=wrap;html=1;labelBackgroundColor=none;fillColor=#1061B0;fontColor=#ffffff;align=center;arcSize=10;strokeColor=#0D5091;metaEdit=1;resizable=0;roundedPerimeter=1;points=[[0.25,0,0],[0.5,0,0],[0.75,0,0],[1,0.25,0],[1,0.5,0],[1,0.75,0],[0.75,1,0],[0.5,1,0],[0.25,1,0],[0,0.75,0],[0,0.5,0],[0,0.25,0]];', 'container': 'rounded=1;whiteSpace=wrap;html=1;fontSize=11;labelBackgroundColor=none;fillColor=#23A2D9;fontColor=#ffffff;align=center;arcSize=10;strokeColor=#0E7DAD;metaEdit=1;resizable=0;roundedPerimeter=1;points=[[0.25,0,0],[0.5,0,0],[0.75,0,0],[1,0.25,0],[1,0.5,0],[1,0.75,0],[0.75,1,0],[0.5,1,0],[0.25,1,0],[0,0.75,0],[0,0.5,0],[0,0.25,0]];', 'data container': 'shape=cylinder3;size=15;whiteSpace=wrap;html=1;boundedLbl=1;rounded=0;labelBackgroundColor=none;fillColor=#23A2D9;fontSize=12;fontColor=#ffffff;align=center;strokeColor=#0E7DAD;metaEdit=1;points=[[0.5,0,0],[1,0.25,0],[1,0.5,0],[1,0.75,0],[0.5,1,0],[0,0.75,0],[0,0.5,0],[0,0.25,0]];resizable=0;', 'component': 'rounded=1;whiteSpace=wrap;html=1;labelBackgroundColor=none;fillColor=#63BEF2;fontColor=#ffffff;align=center;arcSize=6;strokeColor=#2086C9;metaEdit=1;resizable=0;roundedPerimeter=1;points=[[0.25,0,0],[0.5,0,0],[0.75,0,0],[1,0.25,0],[1,0.5,0],[1,0.75,0],[0.75,1,0],[0.5,1,0],[0.25,1,0],[0,0.75,0],[0,0.5,0],[0,0.25,0]];', 'system scope boundary': 'rounded=1;fontSize=11;whiteSpace=wrap;html=1;dashed=1;arcSize=20;fillColor=none;strokeColor=#666666;fontColor=#333333;labelBackgroundColor=none;align=left;verticalAlign=bottom;labelBorderColor=none;spacingTop=0;spacing=10;dashPattern=8 4;metaEdit=1;rotatable=0;perimeter=rectanglePerimeter;noLabel=0;labelPadding=0;allowArrows=0;connectable=0;expand=0;recursiveResize=0;editable=1;pointerEvents=0;absoluteArcSize=1;points=[[0.25,0,0],[0.5,0,0],[0.75,0,0],[1,0.25,0],[1,0.5,0],[1,0.75,0],[0.75,1,0],[0.5,1,0],[0.25,1,0],[0,0.75,0],[0,0.5,0],[0,0.25,0]];', 'container scope boundary': 'rounded=1;fontSize=11;whiteSpace=wrap;html=1;dashed=1;arcSize=20;fillColor=none;strokeColor=#666666;fontColor=#333333;labelBackgroundColor=none;align=left;verticalAlign=bottom;labelBorderColor=none;spacingTop=0;spacing=10;dashPattern=8 4;metaEdit=1;rotatable=0;perimeter=rectanglePerimeter;noLabel=0;labelPadding=0;allowArrows=0;connectable=0;expand=0;recursiveResize=0;editable=1;pointerEvents=0;absoluteArcSize=1;points=[[0.25,0,0],[0.5,0,0],[0.75,0,0],[1,0.25,0],[1,0.5,0],[1,0.75,0],[0.75,1,0],[0.5,1,0],[0.25,1,0],[0,0.75,0],[0,0.5,0],[0,0.25,0]];', 'message bus container': 'shape=cylinder3;size=15;direction=south;whiteSpace=wrap;html=1;boundedLbl=1;rounded=0;labelBackgroundColor=none;fillColor=#23A2D9;fontSize=12;fontColor=#ffffff;align=center;strokeColor=#0E7DAD;metaEdit=1;points=[[0.5,0,0],[1,0.25,0],[1,0.5,0],[1,0.75,0],[0.5,1,0],[0,0.75,0],[0,0.5,0],[0,0.25,0]];resizable=0;', 'web browser container': 'shape=mxgraph.c4.webBrowserContainer2;whiteSpace=wrap;html=1;boundedLbl=1;rounded=0;labelBackgroundColor=none;strokeColor=#118ACD;fillColor=#23A2D9;strokeColor=#118ACD;strokeColor2=#0E7DAD;fontSize=12;fontColor=#ffffff;align=center;metaEdit=1;points=[[0.5,0,0],[1,0.25,0],[1,0.5,0],[1,0.75,0],[0.5,1,0],[0,0.75,0],[0,0.5,0],[0,0.25,0]];resizable=0;'}


def space(model):
    for shape in model.iter("mxGeometry"):
        if shape.get("relative") == "1":
            continue
        for axis in ("x", "y"):
            if axis in shape.attrib:
                shape.set(axis, f"{float(shape.get(axis)) * 1.18:g}")
        # Leave extra room in boundary boxes for the expanded children.
    for point in model.iter("mxPoint"):
        for axis in ("x", "y"):
            if axis in point.attrib:
                point.set(axis, f"{float(point.get(axis)) * 1.18:g}")
    for size in ("pageWidth", "pageHeight"):
        if size in model.attrib:
            model.set(size, str(round(float(model.get(size)) * 1.18)))


def remap(source, target):
    tree = ET.parse(source)
    for model in tree.findall(".//mxGraphModel"):
        root = model.find("root")
        if any(node.get("c4Name") for node in root.findall("object")):
            raise ValueError(f"{source}: already contains C4 metadata; use an original export")
        for cell in root.findall("mxCell"):
            label = cell.get("value", "")
            style = cell.get("style", "")
            if cell.get("vertex") != "1" or not label or not cell.get("id") or "shape=image" in style:
                continue
            if cell.get("id") in {"title", "key", "view-key"}:
                continue
            lines = [x.strip() for x in label.replace("\u00a0", " ").splitlines() if x.strip()]
            name = lines[0]
            match = C4_TYPE.search(label.replace("\u00a0", " "))
            boundary = "dashed=1" in style and "fillColor=none" in style
            kind = match.group(1) if match else ("Boundary" if boundary else "Container")
            if boundary:
                cell[0].set("width", f"{float(cell[0].get('width')) * 1.18:g}")
                cell[0].set("height", f"{float(cell[0].get('height')) * 1.18:g}")
            if name in AWS and source.stem in {"Deploy-EKS-OSS", "Deploy-AWS-Managed"}:
                icon = ET.SubElement(root, "mxCell", id=cell.get("id") + "-aws",
                    vertex="1", parent=cell.get("id"),
                    style="shape=mxgraph.aws4.resourceIcon;resIcon=mxgraph.aws4."
                          + AWS[name] + ";fillColor=#232f3e;strokeColor=none;connectable=0;")
                ET.SubElement(icon, "mxGeometry", {"as": "geometry", "width": "26",
                    "height": "26", "x": "8", "y": "8"})
            if not match and not boundary and re.search(
                r"^(?:\d+[A-Z]?\. )?(?:Applicant(?: or staff)?|Credit reviewer|Operator|Underwriter)(?:$| ·)", name
            ):
                kind = "Person"
            palette = kind.lower()
            if boundary:
                palette = "container scope boundary" if "L3-" in source.stem else "system scope boundary"
                kind = "ContainerScopeBoundary" if palette.startswith("container") else "SystemScopeBoundary"
            elif kind == "Container" and re.search(r"postgresql|redis|database|clickhouse", label, re.I):
                palette = "data container"
            elif kind == "Container" and re.search(r"^hc\.|^kafka\b", name, re.I):
                palette = "message bus container"
            cell.set("style", C4_STYLES.get(palette, C4_STYLES["container"]))
            key = cell.attrib.pop("id")
            cell.attrib.pop("value", None)
            index = list(root).index(cell)
            root.remove(cell)
            technology = match.group(0)[1:-1].partition(":")[2].strip() if match else ""
            description = " ".join(x for x in lines[1:] if not C4_TYPE.search(x))
            obj = ET.Element("object", id=key, placeholders="1", c4Name=name,
                c4Type=kind, c4Technology=technology, c4Description=description,
                label=('<font style="font-size:16px"><b>%c4Name%</b></font>'
                       + ('<div>[%c4Type%: %c4Technology%]</div>' if technology
                          else '<div>[%c4Type%]</div>')
                       + '<div><font style="font-size:11px">%c4Description%</font></div>'))
            if boundary:
                obj.set("c4Application", "Container" if kind.startswith("Container") else "Software System")
                obj.set("label", "<b>%c4Name%</b><div>[%c4Application%]</div>")
            obj.append(cell)
            root.insert(index, obj)
        space(model)
    ET.indent(tree)
    tree.write(target, encoding="utf-8", xml_declaration=True)


if __name__ == "__main__":
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    for source in sorted(args.source.glob("*.drawio")):
        remap(source, args.output / source.name)
