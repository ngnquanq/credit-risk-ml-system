"""Pure layout: the page header, the grid positions and the native filters. No Superset imports, so unit tests
can check it directly."""

from ..spec import stable_uuid

NAV = (("crs-credit-operations", "Credit operations"), ("crs-risk-policy", "Risk and policy"),
       ("crs-model-stability", "Model stability"), ("crs-governance", "Governance"))
LOGO = ('<svg width="26" height="26" viewBox="0 0 28 28" aria-hidden="true"><rect width="28" height="28" rx="8" '
        'fill="#C8102E"></rect><path d="M8 18 L13 10 L16 15 L20 9" stroke="#FFFFFF" stroke-width="2.4" fill="none" '
        'stroke-linecap="round" stroke-linejoin="round"></path></svg>')


class Header:
    """The artboards' page header: brand, links between the four dashboards, title and the one-line question."""

    def __init__(self, dash):
        self.key, self.width, self.height = "header", 12, 16
        current = " crs-nav-current"  # on a span: the sanitizer drops class names on <a>
        links = "".join(
            f'<a href="/superset/dashboard/{slug}/"><span class="crs-nav-link{current if slug == dash.slug else ""}">'
            f'{title}</span></a>'
            for slug, title in NAV)
        self.code = (f'<div class="crs-header"><div class="crs-brand">{LOGO}<span>CRS Lending · Analytics</span>'
                     f'<div class="crs-nav">{links}</div></div>'
                     f'<h1>{dash.title}</h1><p>{dash.question}</p></div>')


def native_filters(dash, datasets):
    out = []
    for f in dash.filters:
        fid = "NATIVE_FILTER-" + stable_uuid("filter", dash.key, f.key)[:12]
        base = {"id": fid, "name": f.name, "description": "", "cascadeParentIds": [], "type": "NATIVE_FILTER",
                "scope": {"rootPath": ["ROOT_ID"], "excluded": []}}
        if f.kind == "time":
            out.append({**base, "filterType": "filter_time", "targets": [{}], "controlValues": {},
                        "defaultDataMask": {"filterState": {"value": f.default},
                                            "extraFormData": {"time_range": f.default}}})
            continue
        present = [k for k in f.datasets if datasets.get(k) is not None]
        if not present:
            continue
        out.append({**base, "filterType": "filter_select",
                    "targets": [{"datasetId": datasets[present[0]].id, "column": {"name": f.column}}],
                    "controlValues": {"enableEmptyFilter": False, "defaultToFirstItem": False, "multiSelect": True,
                                      "searchAllOptions": False, "inverseSelection": False},
                    "defaultDataMask": {"filterState": {}, "extraFormData": {}}})
    return out


def positions(dash, charts, datasets):
    """Header, then one grid ROW per spec row. Heights are in grid units (about 8 px)."""
    positions = {
        "DASHBOARD_VERSION_KEY": "v2",
        "ROOT_ID": {"id": "ROOT_ID", "type": "ROOT", "children": ["GRID_ID"]},
        "GRID_ID": {"id": "GRID_ID", "type": "GRID", "parents": ["ROOT_ID"], "children": []},
        "HEADER_ID": {"id": "HEADER_ID", "type": "HEADER", "meta": {"text": dash.title}},
    }
    rows = [[Header(dash)]] + dash.rows
    for r, items in enumerate(rows):
        row_id = f"ROW-{r}"
        positions["GRID_ID"]["children"].append(row_id)
        positions[row_id] = {"id": row_id, "type": "ROW", "parents": ["ROOT_ID", "GRID_ID"], "children": [],
                             "meta": {"background": "BACKGROUND_TRANSPARENT"}}
        for item in items:
            if hasattr(item, "code"):
                key = f"MARKDOWN-{dash.key}-{item.key}"
                meta = {"width": item.width, "height": item.height, "code": item.code}
                kind = "MARKDOWN"
            else:
                if item.key not in charts:
                    continue
                chart = charts[item.key]
                key = f"CHART-{item.key}"
                meta = {"width": item.width, "height": item.height, "chartId": chart.id, "sliceName": item.title,
                        "uuid": item.uuid}
                kind = "CHART"
            positions[row_id]["children"].append(key)
            positions[key] = {"id": key, "type": kind, "children": [], "meta": meta,
                              "parents": ["ROOT_ID", "GRID_ID", row_id]}
    return positions
