import ast
import re
import xml.etree.ElementTree as ET
from pathlib import Path


ROOT = Path(__file__).resolve().parents[3]


def test_every_reporting_mart_has_scoped_airflow_publication_grants():
    source = ROOT / "services/warehouse-orchestration/warehouse_refresh.py"
    marts = next(
        ast.literal_eval(node.value)
        for node in ast.parse(source.read_text()).body
        if isinstance(node, ast.Assign)
        and any(isinstance(target, ast.Name) and target.id == "REPORTING_MARTS" for target in node.targets)
    )
    template = ROOT / "platform/analytics/data-warehouse/warehouse-airflow.users.xml"
    queries = [node.text for node in ET.parse(template).findall(".//query")]
    targets = {
        match.group(1)
        for query in queries
        if (match := re.fullmatch(
            r"GRANT CREATE TABLE, SELECT, INSERT, DROP TABLE, ALTER TABLE ON application_mart\.(\w+)",
            query,
        ))
    }
    assert targets == set(marts)


def test_airflow_reads_the_policy_review_evidence_and_nothing_else_in_model_monitoring():
    """The retraining DAG builds its policy review package from these two tables; the grant is read-only."""
    template = ROOT / "platform/analytics/data-warehouse/warehouse-airflow.users.xml"
    queries = [node.text for node in ET.parse(template).findall(".//query")]
    reads = {q for q in queries if q.startswith("GRANT SELECT ON model_monitoring.")}
    assert reads == {
        "GRANT SELECT ON model_monitoring.model_score_bin_edges",
        "GRANT SELECT ON model_monitoring.policy_strategy_curve",
        "GRANT SELECT ON model_monitoring.policy_recommendation",
    }
