"""ALB, API Gateway (REST) and WAFv2 data planes against the emulator, in front of a throwaway backend.

The backend must be on the emulator's Docker network (the emulator did not reach a server on the host). On the lab:

    docker run -d --rm --name crs-probe-backend --network mlops --ip 192.168.49.60 python:3.12.7-slim python -c '
    from http.server import *
    class H(BaseHTTPRequestHandler):
        def do_GET(s): s.send_response(200); s.end_headers(); s.wfile.write(b"backend-ok")
    ThreadingHTTPServer(("0.0.0.0", 18999), H).serve_forever()'

Prints PASS/FAIL per behaviour and removes what it created. Source probes/env.sh first.
"""

import os
import time
import uuid

import boto3
import requests

RUN = f"probe-{uuid.uuid4().hex[:8]}"
IP, BPORT = os.environ.get("BACKEND_IP", "192.168.49.60"), int(os.environ.get("BACKEND_PORT", "18999"))
EMU = os.environ["AWS_ENDPOINT_URL"]
CA = os.environ["AWS_CA_BUNDLE"]
results, cleanup = [], []


def step(name):
    def deco(fn):
        try:
            results.append((name, "PASS", fn()))
        except Exception as e:  # noqa
            results.append((name, "FAIL", f"{type(e).__name__}: {str(e)[:300]}"))
        print(*results[-1], flush=True)

    return deco


def wait(fn, seconds=60, every=3):
    end = time.time() + seconds
    while True:
        try:
            out = fn()
        except requests.RequestException as e:
            out, last = None, e
        else:
            last = None
        if out or time.time() > end:
            if last:
                raise last
            return out
        time.sleep(every)


def get(url, headers=None):
    return requests.get(url, headers=headers or {}, timeout=10, verify=CA)


ec2, elb, ag, waf = (boto3.client(n) for n in ("ec2", "elbv2", "apigateway", "wafv2"))
alb = {}
rest = {}


@step("alb: a request through the listener reaches the target")
def _():
    vpc = ec2.create_vpc(CidrBlock="10.91.0.0/16")["Vpc"]["VpcId"]
    cleanup.append(lambda: ec2.delete_vpc(VpcId=vpc))
    gw = ec2.create_internet_gateway()["InternetGateway"]["InternetGatewayId"]
    ec2.attach_internet_gateway(InternetGatewayId=gw, VpcId=vpc)
    cleanup.append(lambda: (ec2.detach_internet_gateway(InternetGatewayId=gw, VpcId=vpc),
                            ec2.delete_internet_gateway(InternetGatewayId=gw)))
    subnets = []
    for i, zone in ((1, "a"), (2, "b")):
        sid = ec2.create_subnet(VpcId=vpc, CidrBlock=f"10.91.{i}.0/24",
                                AvailabilityZone=f"us-east-1{zone}")["Subnet"]["SubnetId"]
        subnets.append(sid)
        cleanup.append(lambda sid=sid: ec2.delete_subnet(SubnetId=sid))
    sg = ec2.create_security_group(GroupName=RUN, Description="probe", VpcId=vpc)["GroupId"]
    cleanup.append(lambda: ec2.delete_security_group(GroupId=sg))
    ec2.authorize_security_group_ingress(GroupId=sg, IpPermissions=[
        {"IpProtocol": "tcp", "FromPort": 0, "ToPort": 65535, "IpRanges": [{"CidrIp": "0.0.0.0/0"}]}])
    tg = elb.create_target_group(Name=RUN, Protocol="HTTP", Port=BPORT, VpcId=vpc, TargetType="ip",
                                 HealthCheckIntervalSeconds=5, HealthCheckTimeoutSeconds=3,
                                 HealthyThresholdCount=2)["TargetGroups"][0]["TargetGroupArn"]
    cleanup.append(lambda: (time.sleep(2), elb.delete_target_group(TargetGroupArn=tg)))
    elb.register_targets(TargetGroupArn=tg, Targets=[{"Id": IP, "Port": BPORT, "AvailabilityZone": "all"}])
    lb = elb.create_load_balancer(Name=RUN, Subnets=subnets, SecurityGroups=[sg])["LoadBalancers"][0]
    alb["arn"], alb["url"] = lb["LoadBalancerArn"], f"http://{lb['DNSName']}"
    cleanup.append(lambda: elb.delete_load_balancer(LoadBalancerArn=alb["arn"]))
    listener = elb.create_listener(LoadBalancerArn=alb["arn"], Protocol="HTTP", Port=80,
                                   DefaultActions=[{"Type": "forward", "TargetGroupArn": tg}])
    alb["listener"] = listener["Listeners"][0]["ListenerArn"]
    cleanup.append(lambda: elb.delete_listener(ListenerArn=alb["listener"]))
    r = wait(lambda: (x := get(alb["url"] + "/health")).status_code == 200 and x, 60)
    health = elb.describe_target_health(TargetGroupArn=tg)["TargetHealthDescriptions"][0]["TargetHealth"]["State"]
    assert r, f"no 200 through the load balancer; target health={health}"
    return f"{r.status_code} {r.text} target={health}"


@step("alb: listener rules are applied (fixed response, no backend)")
def _():
    assert "url" in alb, "no load balancer"
    elb.modify_listener(ListenerArn=alb["listener"], DefaultActions=[{"Type": "fixed-response", "FixedResponseConfig": {
        "StatusCode": "200", "ContentType": "text/plain", "MessageBody": "default"}}])
    elb.create_rule(ListenerArn=alb["listener"], Priority=10,
                    Conditions=[{"Field": "path-pattern", "Values": ["/blocked/*"]}],
                    Actions=[{"Type": "fixed-response", "FixedResponseConfig": {"StatusCode": "404"}}])
    time.sleep(2)
    got = (get(alb["url"] + "/health").status_code, get(alb["url"] + "/blocked/x").status_code)
    assert got == (200, 404), f"codes={got}"
    return "default 200, path rule 404"


@step("api gateway: HTTP proxy integration reaches the backend")
def _():
    api = ag.create_rest_api(name=RUN)
    rest["id"] = api["id"]
    cleanup.append(lambda: ag.delete_rest_api(restApiId=api["id"]))
    res = ag.create_resource(restApiId=api["id"], parentId=api["rootResourceId"], pathPart="health")["id"]
    ag.put_method(restApiId=api["id"], resourceId=res, httpMethod="GET", authorizationType="NONE")
    ag.put_integration(restApiId=api["id"], resourceId=res, httpMethod="GET", type="HTTP_PROXY",
                       integrationHttpMethod="GET", uri=f"http://{IP}:{BPORT}/health")
    ag.create_deployment(restApiId=api["id"], stageName="t")
    candidates = {
        "host header": (f"{EMU}/t/health", {"Host": f"{api['id']}.execute-api.us-east-1.amazonaws.com"}),
        "path /restapis": (f"{EMU}/restapis/{api['id']}/t/_user_request_/health", {}),
        "path /_aws": (f"{EMU}/_aws/execute-api/{api['id']}/t/health", {}),
    }
    seen = []
    for label, (url, headers) in candidates.items():
        r = get(url, headers)
        seen.append(f"{label}={r.status_code}")
        if r.status_code == 200 and "backend-ok" in r.text:
            rest["url"], rest["headers"] = url, headers
            return f"200 via {label}"
    raise AssertionError("no invoke form answered: " + ", ".join(seen))


@step("api gateway: a deployed stage answers (MOCK integration)")
def _():
    assert "id" in rest, "no API"
    root = next(i["id"] for i in ag.get_resources(restApiId=rest["id"])["items"] if i["path"] == "/")
    res = ag.create_resource(restApiId=rest["id"], parentId=root, pathPart="mock")["id"]
    ag.put_method(restApiId=rest["id"], resourceId=res, httpMethod="GET", authorizationType="NONE")
    ag.put_integration(restApiId=rest["id"], resourceId=res, httpMethod="GET", type="MOCK",
                       requestTemplates={"application/json": '{"statusCode": 200}'})
    ag.put_method_response(restApiId=rest["id"], resourceId=res, httpMethod="GET", statusCode="200")
    ag.put_integration_response(restApiId=rest["id"], resourceId=res, httpMethod="GET", statusCode="200")
    ag.create_deployment(restApiId=rest["id"], stageName="t")
    rest["url"] = f"{EMU}/t/mock"
    rest["headers"] = {"Host": f"{rest['id']}.execute-api.us-east-1.amazonaws.com"}
    r = get(rest["url"], rest["headers"])
    assert r.status_code == 200, f"{r.status_code} {r.text[:120]}"
    return "200 through the execute-api host name"


@step("api gateway: stage throttling answers 429")
def _():
    assert "url" in rest, "no working invoke URL"
    ag.update_stage(restApiId=rest["id"], stageName="t", patchOperations=[
        {"op": "replace", "path": "/*/*/throttling/rateLimit", "value": "1"},
        {"op": "replace", "path": "/*/*/throttling/burstLimit", "value": "1"}])
    time.sleep(2)
    codes = [get(rest["url"], rest["headers"]).status_code for _ in range(15)]
    assert 429 in codes, f"codes={sorted(set(codes))}"
    return f"429 on {codes.count(429)} of {len(codes)}"


def block_acl():
    visibility = {"SampledRequestsEnabled": True, "CloudWatchMetricsEnabled": True, "MetricName": RUN}
    acl = waf.create_web_acl(
        Name=RUN, Scope="REGIONAL", DefaultAction={"Allow": {}}, VisibilityConfig=visibility,
        Rules=[{"Name": "bad-header", "Priority": 0, "Action": {"Block": {}}, "VisibilityConfig": visibility,
                "Statement": {"ByteMatchStatement": {
                    "SearchString": b"attack", "FieldToMatch": {"SingleHeader": {"Name": "x-probe"}},
                    "PositionalConstraint": "CONTAINS", "TextTransformations": [{"Priority": 0, "Type": "NONE"}]}}}],
    )["Summary"]
    cleanup.append(lambda: waf.delete_web_acl(Name=RUN, Scope="REGIONAL", Id=acl["Id"], LockToken=waf.get_web_acl(
        Name=RUN, Scope="REGIONAL", Id=acl["Id"])["LockToken"]))
    return acl["ARN"]


acl_arn = None
try:
    acl_arn = block_acl()
except Exception as e:  # noqa
    print("waf create_web_acl FAIL", type(e).__name__, str(e)[:200])


def blocked(arn, url, headers):
    waf.associate_web_acl(WebACLArn=acl_arn, ResourceArn=arn)
    cleanup.append(lambda: waf.disassociate_web_acl(ResourceArn=arn))
    time.sleep(3)
    bad = get(url, {**headers, "x-probe": "attack"}).status_code
    good = get(url, {**headers, "x-probe": "fine"}).status_code
    assert bad == 403 and good == 200, f"matching={bad} clean={good}"
    return f"matching request 403, clean request {good}"


@step("waf on alb: a matching request is blocked")
def _():
    assert acl_arn and "url" in alb, "no ACL or no load balancer"
    return blocked(alb["arn"], alb["url"] + "/health", {})


@step("waf on api gateway stage: a matching request is blocked")
def _():
    assert acl_arn and "url" in rest, "no ACL or no invoke URL"
    return blocked(f"arn:aws:apigateway:us-east-1::/restapis/{rest['id']}/stages/t", rest["url"], rest["headers"])


for undo in reversed(cleanup):
    try:
        undo()
    except Exception as e:  # noqa
        print("cleanup", type(e).__name__, str(e)[:160])
print("summary:", sum(r[1] == "PASS" for r in results), "of", len(results), "run", RUN)
