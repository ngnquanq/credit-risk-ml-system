"""MSK data plane: confluent_kafka admin/produce/consume/commit/lag and kafka-python. Usage: probe_msk.py host:port"""
import os, sys, time, uuid
bs = sys.argv[1]
RF = int(os.environ.get("RF", "1"))
def run(name, fn):
    try: print(name, "PASS", fn(), flush=True)
    except Exception as e: print(name, "FAIL", type(e).__name__, str(e)[:300], flush=True)

from confluent_kafka import Consumer, Producer, TopicPartition
from confluent_kafka.admin import AdminClient, NewTopic
T = "p0.topic." + uuid.uuid4().hex[:6]; G = "p0-group"
admin = AdminClient({"bootstrap.servers": bs})
def create():
    f = admin.create_topics([NewTopic(T, num_partitions=3, replication_factor=RF, config={"retention.ms": "3600000"})])
    for t, fu in f.items(): fu.result(10)
    md = admin.list_topics(timeout=10).topics[T]
    return f"partitions={len(md.partitions)} replicas={[len(p.replicas) for p in md.partitions.values()]}"
run("confluent.create_topic", create)
def produce():
    p = Producer({"bootstrap.servers": bs, "acks": "all", "enable.idempotence": True}); got = []
    for i in range(30): p.produce(T, key=str(i), value=f"v{i}", on_delivery=lambda e, m: got.append(e))
    p.flush(15); return f"delivered={sum(1 for e in got if e is None)}/30"
run("confluent.produce acks=all idempotent", produce)
def consume():
    c = Consumer({"bootstrap.servers": bs, "group.id": G, "enable.auto.commit": False, "auto.offset.reset": "earliest"})
    c.subscribe([T]); n = 0; end = time.time() + 30; last = None
    while n < 30 and time.time() < end:
        m = c.poll(1.0)
        if m and not m.error(): n += 1; last = m
    c.commit(asynchronous=False)
    committed = c.committed([TopicPartition(T, i) for i in range(3)], timeout=10)
    tot = 0; lag = 0
    for tp in committed:
        lo, hi = c.get_watermark_offsets(tp, timeout=10); tot += hi
        lag += hi - max(tp.offset, 0)
    c.close(); return f"consumed={n} committed_sum={sum(max(tp.offset,0) for tp in committed)} end_sum={tot} lag={lag}"
run("confluent.consume + sync commit + lag", consume)
def restart_group():
    c = Consumer({"bootstrap.servers": bs, "group.id": G, "enable.auto.commit": False, "auto.offset.reset": "earliest"})
    c.subscribe([T]); m = c.poll(5.0); c.close(); return "no redelivery after commit" if m is None else "REDELIVERED"
run("confluent.resume from committed offsets", restart_group)
def groups():
    r = admin.list_consumer_groups().result(10); return [g.group_id for g in r.valid]
run("confluent.list_consumer_groups", groups)
def kp():
    from kafka import KafkaProducer, KafkaConsumer
    pr = KafkaProducer(bootstrap_servers=bs); [pr.send(T, b"k%d" % i).get(10) for i in range(5)]; pr.flush()
    co = KafkaConsumer(T, bootstrap_servers=bs, group_id="p0-kp", auto_offset_reset="earliest", consumer_timeout_ms=15000)
    n = 0
    for m in co:
        n += 1
        if n >= 35: break
    return f"kafka-python produced 5 consumed={n}"
run("kafka-python produce/consume", kp)
def txn():
    p = Producer({"bootstrap.servers": bs, "transactional.id": "p0-tx"}); p.init_transactions(10); p.begin_transaction(); p.produce(T, b"tx"); p.commit_transaction(10); return "ok"
run("confluent.transactions (Flink exactly-once sink needs)", txn)
