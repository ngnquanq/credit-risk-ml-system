"""The Discord webhook never lands in a predictable file (L4-14)."""

from pathlib import Path

RECIPE = (Path(__file__).resolve().parents[3] / "make" / "observability-rules.mk").read_text(encoding="utf-8")


def _target() -> str:
    start = RECIPE.index("k8s-discord-webhook:")
    return RECIPE[start:RECIPE.index(".PHONY", start)]


def test_the_webhook_goes_through_a_private_temp_directory_removed_on_exit():
    body = _target()
    assert "umask 077" in body and "mktemp -d" in body and "trap" in body
    assert ".crs-discord-url" not in body and "/tmp/" not in body
