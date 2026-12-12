"""Build every C2 and C3 diagram and export SVG.

    python3 docs/architecture/diagrams/src/build.py            # .drawio only
    python3 docs/architecture/diagrams/src/build.py --export   # also SVG through the draw.io desktop CLI
"""
import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
OUT = os.path.join(HERE, "..", "drawio")
SVG = os.path.join(HERE, "..", "svg")
os.makedirs(OUT, exist_ok=True)

import c2  # noqa: E402,F401  (building the views is the import side effect)
import c3  # noqa: E402,F401

if "--export" in sys.argv:
    os.makedirs(SVG, exist_ok=True)
    for name in sorted(f[:-7] for f in os.listdir(OUT) if f.endswith(".drawio")):
        subprocess.run(["drawio", "-x", "-f", "svg", "-b", "20", "-o", os.path.join(SVG, name + ".svg"), os.path.join(OUT, name + ".drawio")], check=True, capture_output=True)
        print("exported", name)

if "--bundle" in sys.argv:
    # One multi-page draw.io file: the generated C2/C3 views first, then the hand-edited extras.
    import re
    import xml.sax.saxutils as su
    order = ["c2-", "c3-"]
    gen = sorted(f for f in os.listdir(OUT) if f.endswith(".drawio"))
    extra_dir = os.path.join(OUT, "extra")
    extra = sorted(f for f in os.listdir(extra_dir) if f.endswith(".drawio"))
    pages = []
    for d, files in ((OUT, gen), (extra_dir, extra)):
        for f in files:
            body = open(os.path.join(d, f), encoding="utf-8").read()
            m = re.search(r"<diagram\b[^>]*>(.*)</diagram>", body, re.S)
            name = f[:-7]
            pages.append('<diagram id="%s" name=%s>%s</diagram>' % (name, su.quoteattr(name), m.group(1)))
    target = os.path.join(HERE, "..", "all-diagrams.drawio")
    open(target, "w", encoding="utf-8").write('<mxfile host="app.diagrams.net">' + "".join(pages) + "</mxfile>")
    print("bundled", len(pages), "pages")
