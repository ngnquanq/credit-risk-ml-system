"""Read offsets and find a synthetic application on the deployed test broker."""
import argparse
import json
import os
import time


def matches_application(message, app_id):
    if message.key() == app_id.encode():
        return True
    try:
        event = json.loads(message.value())
        if isinstance(event, dict):
            payload = event.get("data", event)
            return isinstance(payload, dict) and payload.get("sk_id_curr") == app_id
    except (TypeError, ValueError):
        pass
    return False


def main():
    from confluent_kafka import Consumer, TopicPartition

    from transport_security.kafka_security import kafka_client_config

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("target", choices=("eks-oss", "aws-managed"))
    parser.add_argument("action", choices=("sum", "offsets", "find"))
    parser.add_argument("topic")
    parser.add_argument("offsets", nargs="?")
    parser.add_argument("application", nargs="?")
    args = parser.parse_args()

    bootstrap = os.environ["KAFKA_BOOTSTRAP_SERVERS"]
    in_cluster = all(host.strip().startswith("kafka-broker.") for host in bootstrap.split(","))
    if in_cluster != (args.target == "eks-oss"):
        raise SystemExit("Kafka bootstrap does not match the requested test target")
    consumer = Consumer({
        "bootstrap.servers": bootstrap,
        "group.id": "crs-smoke-offset-probe",
        "enable.auto.commit": False,
        **kafka_client_config(),
    })
    try:
        if args.action == "find":
            offsets = json.loads(args.offsets)
            consumer.assign([TopicPartition(args.topic, int(part), offset) for part, offset in offsets.items()])
            deadline = time.monotonic() + 20
            while time.monotonic() < deadline:
                message = consumer.poll(1)
                if message is not None and not message.error() and matches_application(message, args.application):
                    return 0
            raise SystemExit(f"Cannot find the synthetic application on {args.topic}")

        meta = consumer.list_topics(timeout=10).topics.get(args.topic)
        if not meta or meta.error or not meta.partitions:
            raise SystemExit("Required smoke-test topic is unavailable")
        offsets = {
            part: consumer.get_watermark_offsets(TopicPartition(args.topic, part), timeout=10)[1]
            for part in meta.partitions
        }
        print(sum(offsets.values()) if args.action == "sum" else json.dumps(offsets))
        return 0
    finally:
        consumer.close()


if __name__ == "__main__":
    raise SystemExit(main())
