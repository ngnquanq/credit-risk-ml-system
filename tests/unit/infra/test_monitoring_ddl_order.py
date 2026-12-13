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


def test_the_make_cpu_patch_also_sets_the_init_container_device():
    text = (ROOT / "make/eks-oss.mk").read_text()
    line = next(row for row in text.splitlines() if row.startswith("TRITON_CPU_PATCH"))
    assert "initContainers/0/env/-" in line and '"TRITON_DEVICE"' in line


def test_the_dbt_image_carries_the_selectors_the_readme_tells_operators_to_use():
    assert "selectors.yml" in (ROOT / "ml_data_mart/Dockerfile").read_text()


def test_sign_offs_are_published_before_the_role_assignments_that_select_them():
    source = (ROOT / "services/model-lifecycle/reporting-publish/main.py").read_text()
    parts = re.search(r"^PARTS = \((.*?)\)", source, re.M).group(1)
    assert parts.index('"sign_offs"') < parts.index('"versions"')
