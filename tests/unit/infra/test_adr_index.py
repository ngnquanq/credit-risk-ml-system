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


def test_index_status_matches_the_status_section_of_each_record():
    index = (ADR / "README.md").read_text()
    rows = re.findall(r"^\| \[(\d{4})\]\(([\w-]+\.md)\) \|.*\| (\w[\w ]*?) \|\s*$", index, re.M)
    assert rows, "no ADR rows parsed from the index"
    wrong = []
    for number, name, status in rows:
        text = (ADR / name).read_text()
        match = re.search(r"^## Status\s+(\w+)", text, re.M)
        if not match or match.group(1).lower() != status.split()[0].lower():
            wrong.append((number, status, match.group(1) if match else None))
    assert not wrong, f"index status differs from the record: {wrong}"
