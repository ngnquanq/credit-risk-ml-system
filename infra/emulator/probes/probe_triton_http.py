"""Triton HTTP checks against the probe pod. Usage: probe_triton_http.py POD_IP"""
import sys, json, urllib.request
ip = sys.argv[1]
def call(path, body=None, method=None):
    r = urllib.request.Request(f"http://{ip}:8000{path}", data=None if body is None else json.dumps(body).encode(), headers={"Content-Type": "application/json"}, method=method or ("POST" if body is not None else "GET"))
    try:
        resp = urllib.request.urlopen(r); return resp.status, resp.read().decode()[:260]
    except Exception as e: return "ERR", str(e)[:200]
print("ready      ", call("/v2/health/ready"))
print("infer      ", call("/v2/models/credit_risk/infer", {"inputs": [{"name": "input__0", "shape": [2, 5], "datatype": "FP32", "data": [0.1] * 10}]}))
print("index      ", call("/v2/repository/index", {}))
print("unload     ", call("/v2/repository/models/credit_risk/unload", {}))
print("load       ", call("/v2/repository/models/credit_risk/load", {}))
print("model ready", call("/v2/models/credit_risk/ready"))
