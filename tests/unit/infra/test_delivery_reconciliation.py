import re
from pathlib import Path


def test_outcome_traceability_paths_exist():
    root = Path(__file__).resolve().parents[3]
    document = (root / "docs/03-handoff/delivery-reconciliation.md").read_text(encoding="utf-8")
    section = document.split("## Outcome traceability\n", 1)[1].split("\n## ", 1)[0]
    rows = [line for line in section.splitlines() if line.startswith("| O")]
    assert {row.split()[1] for row in rows} >= {"O1", "O2", "O3", "O4", "O5", "O6"}
    paths = re.findall(r"`([^`]+)`", "\n".join(rows))
    assert paths
    assert not [path for path in paths if not (root / path).exists()]
