"""Retired dashboards are listed by slug and never collide with a current dashboard."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "platform/analytics/superset"))

from crs_bi.apply.objects import RETIRED_SLUGS  # noqa: E402
from crs_bi.dashboards import ALL  # noqa: E402


def test_old_single_page_dashboard_is_retired():
    assert "crs-credit-decisions" in RETIRED_SLUGS


def test_no_current_dashboard_is_retired():
    assert not set(RETIRED_SLUGS) & {d.slug for d in ALL}
