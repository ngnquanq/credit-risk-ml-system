import json, sys
from confluent_kafka import Producer
from confluent_kafka.admin import AdminClient, NewTopic
bs = sys.argv[1]; a = AdminClient({"bootstrap.servers": bs})
for t in ("p0.flink.in", "p0.flink.out"):
    for fu in a.create_topics([NewTopic(t, 1, 1)]).values(): fu.result(10)
p = Producer({"bootstrap.servers": bs, "acks": "all"})
for i in range(20): p.produce("p0.flink.in", json.dumps({"id": i, "v": f"row{i}"}))
p.flush(10); print("prepared 20 rows")
