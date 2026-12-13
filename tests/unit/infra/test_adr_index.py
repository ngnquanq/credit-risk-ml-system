"""The ADR index lists every record in the folder, and every listed record exists."""

from __future__ import annotations

import re
from pathlib import Path

ADR = Path(__file__).resolve().parents[3] / "docs/adr"


def test_every_adr_file_is_in_the_index_and_every_link_resolves():
    index = (ADR / "README.md").read_text()
    files = sorted(p.name for p in ADR.glob("[0-9][0-9][0-9][0-9]-*.md"))
    missing = [name for name in files if name not in index]
    assert not missing, f"not in docs/adr/README.md: {missing}"
    linked = set(re.findall(r"\((?:\./)?(\d{4}-[\w-]+\.md)\)", index))
    assert not [name for name in linked if not (ADR / name).exists()]
