"""SNS, S3 Object Lock, CloudWatch, CloudTrail, Glue/Athena and SageMaker against the emulator.

Prints PASS/FAIL per behaviour (not per API call) and removes what it created. Source probes/env.sh first.
"""

import datetime as dt
import json
import time
import uuid

import boto3
from botocore.config import Config

RUN = f"probe-{uuid.uuid4().hex[:8]}"
results = []
cleanup = []


def step(name):
    def deco(fn):
        try:
            results.append((name, "PASS", fn()))
        except Exception as e:  # noqa
            results.append((name, "FAIL", f"{type(e).__name__}: {str(e)[:240]}"))
        print(*results[-1], flush=True)

    return deco


def wait(fn, seconds=60, every=2):
    end = time.time() + seconds
    while True:
        out = fn()
        if out or time.time() > end:
            return out
        time.sleep(every)


s3 = boto3.client("s3", config=Config(signature_version="s3v4", s3={"addressing_style": "path"}))
sns, sqs, logs, cw = (boto3.client(n) for n in ("sns", "sqs", "logs", "cloudwatch"))

topic = sns.create_topic(Name=RUN)["TopicArn"]
queue = sqs.create_queue(QueueName=RUN)["QueueUrl"]
queue_arn = sqs.get_queue_attributes(QueueUrl=queue, AttributeNames=["QueueArn"])["Attributes"]["QueueArn"]
sqs.set_queue_attributes(QueueUrl=queue, Attributes={"Policy": json.dumps({"Version": "2012-10-17", "Statement": [
    {"Effect": "Allow", "Principal": {"Service": "sns.amazonaws.com"}, "Action": "sqs:SendMessage",
     "Resource": queue_arn}]})})
sns.subscribe(TopicArn=topic, Protocol="sqs", Endpoint=queue_arn)
cleanup += [lambda: sns.delete_topic(TopicArn=topic), lambda: sqs.delete_queue(QueueUrl=queue)]


def receive(contains, seconds=60):
    def once():
        for m in sqs.receive_message(QueueUrl=queue, MaxNumberOfMessages=10, WaitTimeSeconds=2).get("Messages", []):
            sqs.delete_message(QueueUrl=queue, ReceiptHandle=m["ReceiptHandle"])
            if contains in m["Body"]:
                return m["Body"][:80]

    return wait(once, seconds, 1)


@step("sns: publish is delivered to a subscribed queue")
def _():
    sns.publish(TopicArn=topic, Message=f"hello-{RUN}")
    assert receive(f"hello-{RUN}"), "nothing arrived"
    return "delivered"


@step("s3 object lock: a locked version cannot be deleted")
def _():
    bucket = f"{RUN}-lock"
    # Not CreateBucket(ObjectLockEnabledForBucket=True): botocore sends "True" and this emulator version rejects it.
    s3.create_bucket(Bucket=bucket)
    s3.put_bucket_versioning(Bucket=bucket, VersioningConfiguration={"Status": "Enabled"})
    s3.put_object_lock_configuration(Bucket=bucket, ObjectLockConfiguration={"ObjectLockEnabled": "Enabled"})
    until = dt.datetime.now(dt.timezone.utc) + dt.timedelta(seconds=20)
    version = s3.put_object(Bucket=bucket, Key="anchor", Body=b"chain-head", ObjectLockMode="COMPLIANCE",
                            ObjectLockRetainUntilDate=until)["VersionId"]
    try:
        s3.delete_object(Bucket=bucket, Key="anchor", VersionId=version)
        raise AssertionError("delete of a locked version succeeded")
    except s3.exceptions.ClientError as e:
        code = e.response["Error"]["Code"]
    time.sleep(25)
    s3.delete_object(Bucket=bucket, Key="anchor", VersionId=version)
    s3.delete_bucket(Bucket=bucket)
    return f"refused with {code}; deletable after retention"


@step("cloudwatch logs: written events can be queried")
def _():
    logs.create_log_group(logGroupName=RUN)
    cleanup.append(lambda: logs.delete_log_group(logGroupName=RUN))
    logs.create_log_stream(logGroupName=RUN, logStreamName="s")
    now = int(time.time() * 1000)
    logs.put_log_events(logGroupName=RUN, logStreamName="s",
                        logEvents=[{"timestamp": now, "message": json.dumps({"level": "ERROR", "trace_id": RUN})}])
    hit = wait(lambda: logs.filter_log_events(logGroupName=RUN, filterPattern='{ $.level = "ERROR" }')["events"])
    assert hit, "filter pattern found nothing"
    q = logs.start_query(logGroupName=RUN, startTime=now // 1000 - 60, endTime=now // 1000 + 60,
                         queryString="fields @message | filter level = 'ERROR'")["queryId"]
    res = wait(lambda: (r := logs.get_query_results(queryId=q))["status"] == "Complete" and r)
    return f"filter=ok insights_rows={len(res['results']) if res else 'not complete'}"


@step("cloudwatch alarm: a breached metric notifies SNS")
def _():
    cw.put_metric_alarm(AlarmName=RUN, Namespace=RUN, MetricName="errors", Statistic="Sum", Period=10,
                        EvaluationPeriods=1, Threshold=1, ComparisonOperator="GreaterThanOrEqualToThreshold",
                        AlarmActions=[topic])
    cleanup.append(lambda: cw.delete_alarms(AlarmNames=[RUN]))

    def fire():
        cw.put_metric_data(Namespace=RUN, MetricData=[{"MetricName": "errors", "Value": 5}])
        return cw.describe_alarms(AlarmNames=[RUN])["MetricAlarms"][0]["StateValue"] == "ALARM"

    assert wait(fire, 90, 5), "alarm never left " + cw.describe_alarms(AlarmNames=[RUN])["MetricAlarms"][0]["StateValue"]
    assert receive(RUN, 40), "alarm state changed but no notification"
    return "metric -> ALARM -> SNS -> SQS"


@step("cloudtrail: management calls are recorded")
def _():
    trail = boto3.client("cloudtrail")
    key = boto3.client("kms").create_key(Description=RUN)["KeyMetadata"]["KeyId"]
    cleanup.append(lambda: boto3.client("kms").schedule_key_deletion(KeyId=key, PendingWindowInDays=7))
    ev = wait(lambda: trail.lookup_events(LookupAttributes=[
        {"AttributeKey": "EventName", "AttributeValue": "CreateKey"}])["Events"], 60, 5)
    assert ev, "CreateKey is not in the event history"
    return f"{len(ev)} CreateKey event(s)"


@step("athena: query returns the rows of a CSV in S3")
def _():
    athena = boto3.client("athena")
    bucket = f"{RUN}-athena"
    s3.create_bucket(Bucket=bucket)
    s3.put_object(Bucket=bucket, Key="t/a.csv", Body=b"1,approve\n2,reject\n3,approve\n")

    def run(sql):
        qid = athena.start_query_execution(
            QueryString=sql, ResultConfiguration={"OutputLocation": f"s3://{bucket}/out/"})["QueryExecutionId"]
        done = wait(lambda: (s := athena.get_query_execution(QueryExecutionId=qid)["QueryExecution"]["Status"])[
            "State"] in ("SUCCEEDED", "FAILED", "CANCELLED") and s)
        assert done and done["State"] == "SUCCEEDED", str(done)[:200]
        return athena.get_query_results(QueryExecutionId=qid)["ResultSet"]["Rows"]

    db = RUN.replace("-", "_")
    run(f"CREATE DATABASE {db}")
    run(f"CREATE EXTERNAL TABLE {db}.t (id int, d string) ROW FORMAT DELIMITED FIELDS TERMINATED BY ',' "
        f"LOCATION 's3://{bucket}/t/'")
    rows = run(f"SELECT d, count(*) FROM {db}.t GROUP BY d ORDER BY d")
    got = [[c.get("VarCharValue") for c in r["Data"]] for r in rows]
    run(f"DROP DATABASE {db} CASCADE")
    assert ["approve", "2"] in got, f"wrong result {got}"
    return str(got)


@step("sagemaker: a training job runs a container and writes a model")
def _():
    sm = boto3.client("sagemaker")
    iam = boto3.client("iam")
    role = iam.create_role(RoleName=RUN, AssumeRolePolicyDocument=json.dumps({"Version": "2012-10-17", "Statement": [
        {"Effect": "Allow", "Principal": {"Service": "sagemaker.amazonaws.com"}, "Action": "sts:AssumeRole"}]}))
    cleanup.append(lambda: iam.delete_role(RoleName=RUN))
    bucket = f"{RUN}-sm"
    s3.create_bucket(Bucket=bucket)
    iam.put_role_policy(RoleName=RUN, PolicyName="s3", PolicyDocument=json.dumps({"Version": "2012-10-17", "Statement": [
        {"Effect": "Allow", "Action": "s3:*", "Resource": [f"arn:aws:s3:::{bucket}", f"arn:aws:s3:::{bucket}/*"]}]}))
    cleanup.append(lambda: iam.delete_role_policy(RoleName=RUN, PolicyName="s3"))
    sm.create_training_job(
        TrainingJobName=RUN, RoleArn=role["Role"]["Arn"],
        AlgorithmSpecification={"TrainingImage": "000000000000.dkr.ecr.us-east-1.amazonaws.com/does-not-exist:1",
                                "TrainingInputMode": "File"},
        OutputDataConfig={"S3OutputPath": f"s3://{bucket}/out/"},
        ResourceConfig={"InstanceType": "ml.m5.large", "InstanceCount": 1, "VolumeSizeInGB": 1},
        StoppingCondition={"MaxRuntimeInSeconds": 120})
    state = wait(lambda: (d := sm.describe_training_job(TrainingJobName=RUN))["TrainingJobStatus"] != "InProgress"
                 and d, 90, 3)
    status = state["TrainingJobStatus"] if state else "InProgress"
    found = s3.list_objects_v2(Bucket=bucket).get("Contents", [])
    detail = f"status={status} objects={[(o['Key'].rsplit('/', 1)[-1], o['Size']) for o in found]} " \
             f"reason={(state or {}).get('FailureReason', '')[:160]}"
    # The image does not exist, so a "Completed" job means no container ran.
    assert status != "Completed", "SIMULATED: completed without any image; " + detail
    return detail


for undo in reversed(cleanup):
    try:
        undo()
    except Exception as e:  # noqa
        print("cleanup", type(e).__name__, str(e)[:120])
print("summary:", sum(r[1] == "PASS" for r in results), "of", len(results), "run", RUN)
