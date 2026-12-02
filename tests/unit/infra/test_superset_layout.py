"""Dashboard layout as code: header and nav on every page, every chart placed once, filters target real datasets."""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "platform/analytics/superset"))

from crs_bi.apply import layout  # noqa: E402
from crs_bi.contract import DATASETS  # noqa: E402
from crs_bi.dashboards import ALL  # noqa: E402


class _Row:
    def __init__(self, i):
        self.id = i


def _charts(dash):
    return {c.key: _Row(i) for i, c in enumerate(dash.charts(), start=1)}


def test_every_page_has_the_header_with_itself_marked_current():
    for dash in ALL:
        code = layout.positions(dash, _charts(dash), {})[f"MARKDOWN-{dash.key}-header"]["meta"]["code"]
        assert dash.title in code and dash.question in code
        assert code.count("crs-nav-current") == 1
        current = code.split("crs-nav-current")[0].rsplit('href="', 1)[1]
        assert current.startswith(f"/superset/dashboard/{dash.slug}/")
        assert all(slug in code for slug, _ in layout.NAV)


def test_every_chart_is_placed_once_and_rows_fit_twelve_columns():
    for dash in ALL:
        pos = layout.positions(dash, _charts(dash), {})
        placed = [k for k in pos if k.startswith("CHART-")]
        assert sorted(placed) == sorted(f"CHART-{c.key}" for c in dash.charts())
        for row_id in pos["GRID_ID"]["children"]:
            assert sum(pos[c]["meta"]["width"] for c in pos[row_id]["children"]) <= 12, (dash.key, row_id)


def test_missing_datasets_drop_their_charts_and_filters_quietly():
    for dash in ALL:
        pos = layout.positions(dash, {}, {})
        assert not [k for k in pos if k.startswith("CHART-")]
        assert all(f["filterType"] == "filter_time" for f in layout.native_filters(dash, {}))


def test_select_filters_name_columns_their_datasets_have():
    for dash in ALL:
        for f in dash.filters:
            for key in f.datasets:
                assert f.column in DATASETS[key].column_names, (dash.key, f.key, key)
