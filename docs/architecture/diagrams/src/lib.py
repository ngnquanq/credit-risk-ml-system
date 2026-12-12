"""Draw.io slice builder for the C2 and C3 diagrams.

A Slice holds nodes, Kafka topics, boundary groups and one-way edges, and writes one .drawio file.
Layout is explicit (coordinates and waypoints) so the pictures stay readable; nothing is auto-laid out.
"""
import base64
import os
from xml.sax.saxutils import quoteattr

HERE = os.path.dirname(os.path.abspath(__file__))
LOGO_DIR = os.path.join(HERE, "..", "logos")
OUT_DIR = os.environ.get("DIAGRAM_OUT", os.path.join(HERE, "..", "drawio"))
TABLE_DIR = os.path.join(HERE, "..", "tables")
LOGO = {os.path.splitext(f)[0]: os.path.join(LOGO_DIR, f) for f in os.listdir(LOGO_DIR)}
# AWS resource icons drawn as vector shapes: key -> (draw.io resIcon, colour)
AWSI = {
    "s3": ("s3", "#7AA116"),
    "redis": ("elasticache", "#C925D1"),
    "kms": ("key_management_service", "#DD344C"),
    "user": ("user", "#232F3E"),
}
D = "#232F3E"
DESCS = {}
GC = {"aws": "#232F3E", "vpc": "#248814", "eks": "#ED7100", "ns": "#7D8998", "mng": "#8C4FFF", "svc": "#7AA116", "msk": "#8C4FFF", "gh": "#495057"}
R, DD, M, P, S, O, C = "#E8590C", "#1C7ED6", "#7048E8", "#0B7285", "#2B8A3E", "#868E96", "#232F3E"
class Slice:
    def __init__(s, name, title, sub, legend_note=""):
        s.name, s.title, s.sub, s.note = name, title, sub, legend_note; s.n = {}; s.g = []; s.e = []
    def node(s, i, key, label, x, y, ns=""): x = x * getattr(s, "xs", 1); s.n[i] = dict(key=key, label=label, x=x, y=y, ns=ns, wide=False)
    def pad(s, i, x0, y0, x1, y1): s.n[i] = dict(key="pad", label="", x=x0, y=y0, ns="", wide=False, box=(x0, y0, x1, y1))
    def topic(s, i, label, x, y): x = x * getattr(s, "xs", 1); s.n[i] = dict(key=None, label=label, x=x, y=y, ns="", wide=True)
    def group(s, gid, title, kind, members): s.g.append((gid, title, kind, members))
    def edge(s, a, b, label, col, dashed=False, way=()): way = tuple((x * getattr(s, "xs", 1), y) for x, y in way); s.e.append((a, b, label, col, dashed, way))
    def bbox(s, m):
        if m in s.n:
            n = s.n[m]
            if n["key"] == "pad": return n["box"]
            if n["wide"]: return (n["x"], n["y"], n["x"] + 210, n["y"] + 50)
            return (n["x"] - 55, n["y"] - 6, n["x"] + 111, n["y"] + 56 + 46)
        return s.gb[m]
    def build(s):
        s.gb = {}; out = []
        for gid, title, kind, mem in s.g:
            bs = [s.bbox(m) for m in mem]
            lvl = 0
            x0 = min(b[0] for b in bs) - 24; y0 = min(b[1] for b in bs) - 40; x1 = max(b[2] for b in bs) + 24; y1 = max(b[3] for b in bs) + 14
            s.gb[gid] = (x0, y0, x1, y1)
            c = GC[kind]; fill = "#F8F5FF" if kind == "msk" else "none"
            out.append(f'<mxCell id="{gid}" value={quoteattr(title)} style="rounded=1;arcSize=1;dashed=1;html=0;verticalAlign=top;align=left;spacingLeft=10;spacingTop=4;fontStyle=1;fontSize=14;fontColor={c};strokeColor={c};fillColor={fill};strokeWidth=2;whiteSpace=wrap;" vertex="1" parent="1"><mxGeometry x="{x0}" y="{y0}" width="{x1-x0}" height="{y1-y0}" as="geometry"/></mxCell>')
        for i, n in s.n.items():
            if n["key"] == "pad": continue
            lab = n["label"] + (f"\n[{n['ns']}]" if n["ns"] else "")
            if n["wide"]:
                out.append(f'<mxCell id="{i}" value={quoteattr(lab)} style="rounded=1;html=0;fillColor=#E7F5FF;strokeColor=#1C7ED6;fontStyle=1;fontSize=12;fontColor=#1C7ED6;whiteSpace=wrap;" vertex="1" parent="1"><mxGeometry x="{n["x"]}" y="{n["y"]}" width="210" height="50" as="geometry"/></mxCell>')
                continue
            key = n["key"]
            if key in AWSI:
                ic, col = AWSI[key]
                st = f"outlineConnect=0;fontColor={D};fillColor={col};strokeColor=#ffffff;verticalLabelPosition=bottom;verticalAlign=top;align=center;html=0;fontSize=12;aspect=fixed;shape=mxgraph.aws4.resourceIcon;resIcon=mxgraph.aws4.{ic};"
            elif key in LOGO:
                p = LOGO[key]; mime = "svg+xml" if p.endswith(".svg") else "png"
                data = base64.b64encode(open(p, "rb").read()).decode()
                st = f"shape=image;imageAspect=1;aspect=fixed;image=data:image/{mime},{data};verticalLabelPosition=bottom;verticalAlign=top;align=center;html=0;fontSize=12;fontColor={D};"
            else:
                st = f"rounded=1;html=0;fillColor=#E7F5FF;strokeColor=#1C7ED6;fontStyle=1;fontSize=12;fontColor=#1C7ED6;verticalLabelPosition=bottom;verticalAlign=top;align=center;"
            out.append(f'<mxCell id="{i}" value={quoteattr(lab)} style="{st}" vertex="1" parent="1"><mxGeometry x="{n["x"]}" y="{n["y"]}" width="56" height="56" as="geometry"/></mxCell>')
        for k, (a, b, lab, col, dsh, way) in enumerate(s.e):
            st = f"edgeStyle=orthogonalEdgeStyle;rounded=1;html=0;strokeColor={col};strokeWidth=2;endArrow=block;endFill=1;fontSize=11;fontStyle=1;fontColor={col};labelBackgroundColor=#ffffff;" + ("dashed=1;" if dsh else "")
            if not getattr(s, "noports", False) and s.n[a]["wide"]: st += "exitX=0.5;exitY=1;exitDx=0;exitDy=0;entryX=0.5;entryY=0;entryDx=0;entryDy=0;"
            if not getattr(s, "noports", False) and s.n[b]["wide"]: st += "exitX=0.5;exitY=0;exitDx=0;exitDy=0;entryX=0.5;entryY=1;entryDx=0;entryDy=0;"
            pts = "".join(f'<mxPoint x="{x}" y="{y}"/>' for x, y in way)
            geo = f'<Array as="points">{pts}</Array>' if pts else ""
            lx = '' if getattr(s, 'noports', False) else ' x="-0.7"' if s.n[b]["wide"] else (' x="0.72"' if s.n[a]["wide"] else "")
            out.append(f'<mxCell id="e{k}" value={quoteattr(lab)} style="{st}" edge="1" parent="1" source="{a}" target="{b}"><mxGeometry relative="1"{lx} as="geometry">{geo}</mxGeometry></mxCell>')
        allb = [s.bbox(m) for m in list(s.n) + [g[0] for g in s.g]]
        x0 = min(b[0] for b in allb); y0 = min(b[1] for b in allb); x1 = max(b[2] for b in allb); y1 = max(b[3] for b in allb)
        labels = [n["label"] for n in s.n.values() if n["key"] != "pad"]
        os.makedirs(TABLE_DIR, exist_ok=True)
        names = {R: "request path (caller to the one called)", DD: "data and events (Kafka, Redis, SQL)", M: "model lifecycle", P: "platform wiring", S: "secrets", O: "observability", C: "delivery"}
        lines = ["<!-- Generated by docs/architecture/diagrams/src/build.py. Do not edit by hand. -->", "", "# " + s.title, "", s.sub, "", "Arrow colours in this view: " + ", ".join(names[c] for c in sorted(s.cols()) if c in names) + ". Dashed arrows are asynchronous or periodic.", "", "| Element | Where it runs | What it does |", "|---|---|---|"]
        for i, n in s.n.items():
            if n["key"] == "pad": continue
            what = s.extra.get(n["label"], "")
            where = "Kafka topic" if n["wide"] else (n["ns"] or "")
            lines.append("| %s | %s | %s |" % (n["label"].replace("|", "/"), where.replace("|", "/"), what.replace("|", "/")))
        open(os.path.join(TABLE_DIR, s.name + ".md"), "w").write("\n".join(lines) + "\n")
        open(os.path.join(OUT_DIR, s.name + ".drawio"), "w").write('<mxfile><diagram name="x"><mxGraphModel dx="1400" dy="900" grid="0" page="0"><root><mxCell id="0"/><mxCell id="1" parent="0"/>' + "".join(out) + '</root></mxGraphModel></diagram></mxfile>')
    extra = {}
    def cols(s): return {e[3] for e in s.e}
LEG = [(R, "Request path"), (DD, "Data and events (Kafka, Redis, SQL)"), (M, "Model lifecycle"), (P, "Platform wiring"), (S, "Secrets"), (O, "Observability"), (C, "Delivery")]
