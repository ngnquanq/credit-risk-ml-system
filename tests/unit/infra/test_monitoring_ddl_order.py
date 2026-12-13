import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]


def test_no_alter_runs_before_its_table_is_created():
    created = set()
    for statement in (ROOT / "ml_data_mart/ddl/model_monitoring.sql").read_text().splitlines():
        if statement.startswith("--"):
            continue
        make = re.match(r"CREATE TABLE IF NOT EXISTS (\S+)", statement)
        if make:
            created.add(make.group(1))
        alter = re.match(r"ALTER TABLE (\S+)", statement)
        if alter:
            assert alter.group(1) in created, f"{alter.group(1)} is altered before it is created on a clean database"
