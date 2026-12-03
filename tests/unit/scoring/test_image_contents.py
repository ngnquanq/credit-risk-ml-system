"""Every module of the scoring package is copied into the image (a missing one is a crash loop at import)."""

from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]


def test_dockerfile_copies_every_scoring_module():
    text = (ROOT / "services/scoring/Dockerfile").read_text()
    for module in (ROOT / "services/scoring").glob("*.py"):
        assert f"services/scoring/{module.name}" in text, module.name
