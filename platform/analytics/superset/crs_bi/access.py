"""Roles, least privilege. Data only; `apply.py` writes it to Superset.

Keycloak realm role -> Superset role (AUTH_ROLES_MAPPING). Nobody except Admin gets SQL Lab, dataset or chart
editing, CSV export or database access. Dashboards are visible to a role through DASHBOARD_RBAC (the roles listed
on each dashboard) and data through per-dataset `datasource access` permissions.
"""

from .dashboards import ALL

KEYCLOAK_TO_SUPERSET = {
    "underwriter": ["CRS Ops"],
    "senior_underwriter": ["CRS Ops"],  # overrides (ADR-0025); sees what underwriters see
    "risk_manager": ["CRS Risk"],
    "model_owner": ["CRS Model"],
    "auditor": ["CRS Audit"],
    "admin": ["Admin"],
}
# loan_officer has no mapping: no BI access. A signed-in user with no mapped role gets this empty role.
NO_ACCESS_ROLE = "CRS No Access"
CRS_ROLES = ("CRS Ops", "CRS Risk", "CRS Model", "CRS Audit")

# What a viewer needs to open a dashboard and use its native filters. Everything is read-only.
VIEWER_PERMISSIONS = (
    ("can read", "Dashboard"), ("can read", "Chart"), ("can read", "Dataset"),
    ("can dashboard", "Superset"), ("can explore json", "Superset"), ("can slice", "Superset"),
    ("can read", "DashboardFilterStateRestApi"), ("can write", "DashboardFilterStateRestApi"),
    ("can read", "DashboardPermalinkRestApi"), ("can write", "DashboardPermalinkRestApi"),
    ("can read", "ExploreFormDataRestApi"), ("can write", "ExploreFormDataRestApi"),
    ("can read", "ExplorePermalinkRestApi"), ("can write", "ExplorePermalinkRestApi"),
    ("can read", "Explore"), ("can time_range", "Api"), ("can query", "Api"), ("can query_form_data", "Api"),
    ("can get", "Datasource"), ("can read", "AvailableDomains"), ("can read", "CssTemplate"),
    ("can read", "Tag"), ("can read", "Theme"), ("can userinfo", "UserDBModelView"),
    ("menu access", "Dashboards"),
    ("can get", "MenuApi"), ("can read", "Annotation"), ("can read", "AnnotationLayerRestApi"),
)

# Never granted to a CRS role. The unit test checks that none appears above.
FORBIDDEN_FRAGMENTS = (
    "SQLLab", "SQL Lab", "sqllab", "execute_sql_query", "can csv", "can export", "can write on Dataset",
    "can write on Chart", "can write on Dashboard", "can write on Database", "can share", "can sql_json",
    "can samples", "can drill", "can post on TableSchemaView", "can read on SavedQuery",
    "Security", "all_datasource_access", "all_database_access", "can add", "can edit", "can delete",
)

# Row-level security by branch is prepared and stays disabled until a Keycloak role carries a branch scope.
RLS_BRANCH = {
    "name": "CRS branch scope", "filter_type": "Regular", "clause": "branch_id = '{{ current_username() }}'",
    "tables": ["submission_hourly", "submission_daily", "decision_outcomes_daily"], "roles": [],  # no role listed: applies to nobody until a branch role exists
}


def role_datasets(role):
    """Dataset keys a CRS role may query: the union over the dashboards that list the role."""
    keys = set()
    for dash in ALL:
        if role in dash.roles:
            keys.update(dash.dataset_keys())
    return sorted(keys)


def role_dashboards(role):
    return sorted(d.key for d in ALL if role in d.roles)
