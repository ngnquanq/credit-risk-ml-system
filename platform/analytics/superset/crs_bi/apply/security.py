"""Roles (least privilege, from access.py) and the prepared branch row-level security filter."""

from .. import access
from .common import log


def _pv(sm, permission, view):
    return sm.find_permission_view_menu(permission.replace(" ", "_"), view)


def apply_roles(sm, datasets):
    for name in (access.NO_ACCESS_ROLE, *access.CRS_ROLES):
        if sm.find_role(name) is None:
            sm.add_role(name)
    for name in (access.NO_ACCESS_ROLE, *access.CRS_ROLES):
        role = sm.find_role(name)
        role.permissions = []
        if name == access.NO_ACCESS_ROLE:
            continue
        for permission, view in access.VIEWER_PERMISSIONS:
            pv = _pv(sm, permission, view)
            if pv is None:
                log(f"permission not found, skipped: {permission} on {view}")
                continue
            sm.add_permission_role(role, pv)
        for key in access.role_datasets(name):
            dataset = datasets.get(key)
            if dataset is None:
                continue
            perm = dataset.get_perm()
            pv = sm.find_permission_view_menu("datasource_access", perm) or \
                sm.add_permission_view_menu("datasource_access", perm)
            sm.add_permission_role(role, pv)
    log("roles: " + ", ".join(access.CRS_ROLES))


def apply_rls(datasets):
    from superset.connectors.sqla.models import RowLevelSecurityFilter
    from superset.extensions import db

    spec = access.RLS_BRANCH
    rls = db.session.query(RowLevelSecurityFilter).filter_by(name=spec["name"]).one_or_none()
    if rls is None:
        rls = RowLevelSecurityFilter(name=spec["name"])
        db.session.add(rls)
    rls.filter_type, rls.clause = spec["filter_type"], spec["clause"]
    rls.tables = [datasets[k] for k in spec["tables"] if datasets.get(k) is not None]
    rls.roles = []   # prepared, applies to nobody
    db.session.flush()
