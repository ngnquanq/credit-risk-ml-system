"""MSK SASL/SCRAM over TLS on a single-broker emulator cluster."""
import json, os, time, boto3
ec2 = boto3.client("ec2"); k = boto3.client("kafka"); sm = boto3.client("secretsmanager"); kms = boto3.client("kms")
subs = [s["SubnetId"] for s in ec2.describe_subnets()["Subnets"] if s["CidrBlock"].startswith("10.50")]; sg = ec2.describe_security_groups()["SecurityGroups"][0]["GroupId"]
key = kms.create_key(Description="msk-scram")["KeyMetadata"]["KeyId"]
pw = os.urandom(12).hex()
sec = sm.create_secret(Name="AmazonMSK_p0", KmsKeyId=key, SecretString=json.dumps({"username": "p0user", "password": pw}))["ARN"]
r = k.create_cluster(ClusterName="p0-scram", KafkaVersion="3.6.0", NumberOfBrokerNodes=1,
    BrokerNodeGroupInfo={"InstanceType": "kafka.t3.small", "ClientSubnets": subs[:1], "SecurityGroups": [sg]},
    EncryptionInfo={"EncryptionInTransit": {"ClientBroker": "TLS"}}, ClientAuthentication={"Sasl": {"Scram": {"Enabled": True}}})
arn = r["ClusterArn"]; time.sleep(3)
try: print("associate:", k.batch_associate_scram_secret(ClusterArn=arn, SecretArnList=[sec]).get("UnprocessedScramSecrets"))
except Exception as e: print("associate FAIL", type(e).__name__, str(e)[:200])
b = k.get_bootstrap_brokers(ClusterArn=arn); print({x: v for x, v in b.items() if x.startswith("Bootstrap")})
from confluent_kafka.admin import AdminClient, NewTopic
conf = {"bootstrap.servers": b.get("BootstrapBrokerStringSaslScram"), "security.protocol": "SASL_SSL", "sasl.mechanism": "SCRAM-SHA-512",
        "sasl.username": "p0user", "sasl.password": pw, "ssl.ca.location": os.environ["AWS_CA_BUNDLE"], "socket.timeout.ms": 8000}
a = AdminClient(conf)
try:
    for fu in a.create_topics([NewTopic("p0.scram", 1, 1)]).values(): fu.result(15)
    print("SCRAM create_topic PASS")
    from confluent_kafka import Producer, Consumer
    p = Producer(conf | {"acks": "all"}); got = []; p.produce("p0.scram", b"x", on_delivery=lambda e, m: got.append(e)); p.flush(10)
    c = Consumer(conf | {"group.id": "g", "auto.offset.reset": "earliest"}); c.subscribe(["p0.scram"]); n = 0; end = time.time() + 20
    while n < 1 and time.time() < end:
        m = c.poll(1)
        if m and not m.error(): n += 1
    print("SCRAM produce/consume PASS", got, n)
except Exception as e: print("SCRAM FAIL", type(e).__name__, str(e)[:250])
wrong = dict(conf, **{"sasl.password": "wrong"})
try:
    AdminClient(wrong).list_topics(timeout=8); print("wrong password ACCEPTED (auth not enforced)")
except Exception as e: print("wrong password rejected:", str(e)[:120])
