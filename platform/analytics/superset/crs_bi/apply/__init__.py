"""Write the specs into Superset. Idempotent: every object is found by its stable uuid, so renaming a chart,
dashboard or dataset updates it in place instead of creating a duplicate. Run inside the Superset image.

common.py    connections, dataset registration, lookup by uuid
layout.py    page header, grid positions, native filters (pure, unit-tested)
objects.py   charts and dashboards
security.py  roles and row-level security
"""

import sys

from ..contract import CH, DATASETS, OPS
from ..dashboards import ALL
from .common import connect, log, register_dataset
from .objects import apply_dashboard, retire_dashboards
from .security import apply_rls, apply_roles


def provision():
    from superset.extensions import db, security_manager

    databases = {kind: connect(kind) for kind in (OPS, CH)}
    datasets = {key: register_dataset(spec, databases) for key, spec in DATASETS.items()}
    db.session.commit()
    apply_roles(security_manager, datasets)
    db.session.commit()
    for dash in ALL:
        apply_dashboard(dash, datasets, security_manager)
    retire_dashboards({spec.uuid for dash in ALL for spec in dash.charts()})
    apply_rls(datasets)
    db.session.commit()
    log("done")


def main():
    from superset.app import create_app

    with create_app().app_context():
        provision()


if __name__ == "__main__":
    sys.exit(main())
