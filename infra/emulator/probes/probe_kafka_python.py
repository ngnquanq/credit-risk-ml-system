"""kafka-python (Feast's pinned version) produce/consume. Usage: probe_kafka_python.py host:port"""
import sys, uuid
from kafka import KafkaProducer, KafkaConsumer, KafkaAdminClient
from kafka.admin import NewTopic
bs = sys.argv[1]; t = "p0.kp." + uuid.uuid4().hex[:6]
adm = KafkaAdminClient(bootstrap_servers=bs)
adm.create_topics([NewTopic(t, 1, 1)])
pr = KafkaProducer(bootstrap_servers=bs, acks="all")
for i in range(5): pr.send(t, b"k%d" % i).get(15)
pr.flush()
co = KafkaConsumer(t, bootstrap_servers=bs, group_id="p0-kp", auto_offset_reset="earliest", enable_auto_commit=False, consumer_timeout_ms=20000)
n = sum(1 for _ in zip(range(5), co))
co.commit()
print("kafka-python PASS produced=5 consumed=%d committed=%s" % (n, co.committed(list(co.assignment())[0])))
