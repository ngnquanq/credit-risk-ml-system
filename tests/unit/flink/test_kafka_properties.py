"""Flink SQL gets the Kafka security properties; the job files stay plain Python with no secrets of their own."""

import sys
from pathlib import Path

JOBS = Path(__file__).resolve().parents[3] / "services/stream-features/flink/jobs"
sys.path.insert(0, str(JOBS))

from kafka_security import flink_kafka_properties  # noqa: E402


def test_each_kafka_table_in_both_jobs_takes_the_properties():
    for job in ("cdc_application_etl.py", "bureau_aggregation_etl.py"):
        text = (JOBS / job).read_text()
        assert text.count("'properties.bootstrap.servers'") == text.count("{kafka_security}") == 2, job
        assert "flink_kafka_properties()" in text


def test_plaintext_leaves_the_sql_as_before():
    assert flink_kafka_properties({}) == ""


def test_scram_over_tls_renders_before_the_next_option():
    env = {"KAFKA_SECURITY_PROTOCOL": "SASL_SSL", "KAFKA_SASL_USERNAME": "u", "KAFKA_SASL_PASSWORD": "p"}
    sql = "'properties.bootstrap.servers' = 'b',\n" + flink_kafka_properties(env) + "            'key.format' = 'raw'"
    assert sql.count("\n") == 4 and sql.splitlines()[1].strip().startswith("'properties.security.protocol'")
