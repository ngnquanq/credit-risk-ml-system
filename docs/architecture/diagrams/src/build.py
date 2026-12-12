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
