"""ElastiCache data plane: SELECT, DB 1, readiness coordinator (EVALSHA/NOSCRIPT), Feast style hashes. Usage: probe_redis.py host port"""
import sys, time, uuid
sys.path.insert(0, "/repo/services/feature-store/feast_repo")
import redis
host, port = sys.argv[1], int(sys.argv[2])
def run(name, fn):
    try: print(name, "PASS", fn(), flush=True)
    except Exception as e: print(name, "FAIL", type(e).__name__, str(e)[:300], flush=True)
import os
DB = int(os.environ.get("REDIS_DB", "1"))
r = redis.Redis(host=host, port=port, db=DB, decode_responses=True, socket_timeout=5)
run("PING", r.ping)
run("INFO server", lambda: {k: r.info("server").get(k) for k in ("redis_version", "redis_mode")})
def select():
    r0 = redis.Redis(host=host, port=port, db=0); r0.set("p0:k", "db0"); r.set("p0:k", "db1")
    return f"db0={r0.get('p0:k')} db1={r.get('p0:k')}"
run("SELECT 0/1 isolation", select)
def lua():
    sha = r.script_load("return redis.call('SET', KEYS[1], ARGV[1])")
    r.evalsha(sha, 1, "p0:lua", "v")
    r.script_flush(); 
    try: r.evalsha(sha, 1, "p0:lua", "v"); return "NOSCRIPT not raised after SCRIPT FLUSH"
    except redis.exceptions.NoScriptError: return "NoScriptError raised after flush (as real Redis)"
run("EVALSHA + NOSCRIPT", lua)
def readiness():
    from readiness import ReadinessCoordinator, ReadinessStatus, GROUPS
    now = [1000.0]
    rc = ReadinessCoordinator(r, soft_timeout_s=30, hard_timeout_s=900, redispatch_s=60, clock=lambda: now[0])
    sk = "P0" + uuid.uuid4().hex[:6]; seq = [rc.register_arrival(sk, g) for g in GROUPS]
    again = rc.register_arrival(sk, GROUPS[0])
    assert [s.name for s in seq] == ["PENDING", "PENDING", "READY_FIRST_TIME"], seq
    assert again == ReadinessStatus.ALREADY_READY
    rc.confirm_ready(sk); marker = r.get(f"readiness:dispatched:{sk}")
    # timeout path: only one group arrives, then sweep after the hard timeout
    sk2 = "P0" + uuid.uuid4().hex[:6]; rc.register_arrival(sk2, GROUPS[0]); now[0] += 31
    soft = [x.sk_id_curr for x in rc.sweep().soft]; now[0] += 900
    sw = rc.sweep(); to = [x.sk_id_curr for x in sw.timed_out]; rc.confirm_timeout(sk2)
    # inflight redispatch: claim, no confirm, sweep after redispatch_s
    sk3 = "P0" + uuid.uuid4().hex[:6]
    for g in GROUPS: rc.register_arrival(sk3, g)
    now[0] += 61; rep = rc.sweep().ready_republish
    return f"arrive_seq={[s.name for s in seq]} already={again.name} marker={marker} soft_has_sk2={sk2 in soft} timeout_has_sk2={sk2 in to} republish_has_sk3={sk3 in rep} pending={rc.pending_size()}"
run("ReadinessCoordinator arrive/confirm/sweep", readiness)
def noscript_fallback():
    from readiness import ReadinessCoordinator, GROUPS
    rc = ReadinessCoordinator(r, clock=time.time); r.script_flush()
    sk = "P0" + uuid.uuid4().hex[:6]; return rc.register_arrival(sk, GROUPS[0]).name + " (redis-py Script object reloads on NOSCRIPT)"
run("Script object after SCRIPT FLUSH", noscript_fallback)
def feast_like():
    p = r.pipeline(transaction=False)
    for i in range(200):
        p.hset(f"p0:feast:{i}", mapping={"f1": b"\x01\x02", "f2": b"abc", "_ts:fv": b"\x00" * 8}); p.expire(f"p0:feast:{i}", 600)
    p.execute()
    q = r.pipeline(transaction=False)
    for i in range(200): q.hgetall(f"p0:feast:{i}")
    out = q.execute(); return f"hset/hgetall pipeline fields={len(out[0])} count={len(out)} ttl={r.ttl('p0:feast:0')}"
run("Feast-style HSET/HGETALL pipeline", feast_like)

