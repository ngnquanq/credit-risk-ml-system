"""PyFlink local mini-cluster: Kafka source -> Kafka sink against the emulator MSK. Usage: probe_flink.py host:port"""
import sys
from pyflink.table import EnvironmentSettings, TableEnvironment
bs = sys.argv[1]
t = TableEnvironment.create(EnvironmentSettings.in_batch_mode())
t.get_config().set("parallelism.default", "1")
ddl = lambda name, topic, extra: f"""CREATE TABLE {name} (id INT, v STRING) WITH (
  'connector'='kafka','topic'='{topic}','properties.bootstrap.servers'='{bs}','properties.group.id'='p0-flink',
  'format'='json' {extra})"""
t.execute_sql(ddl("src", "p0.flink.in", ",'scan.startup.mode'='earliest-offset','scan.bounded.mode'='latest-offset'"))
t.execute_sql(ddl("dst", "p0.flink.out", ""))
res = t.execute_sql("SELECT COUNT(*) AS n FROM src").collect()
print("flink source count:", [r[0] for r in res])
t.execute_sql("INSERT INTO dst SELECT id, UPPER(v) FROM src").wait()
print("flink sink done")
