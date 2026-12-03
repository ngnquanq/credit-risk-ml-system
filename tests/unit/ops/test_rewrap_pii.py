"""scripts/ops/rewrap_pii.py against an in-memory fake store and an aiosqlite database (no real DB)."""

import asyncio
import importlib.util
import json
import os
import sys
from pathlib import Path

import pytest
from identity import CompositeKeyWrapper, KmsKeyWrapper, LocalKeyring, PiiCipher
from identity.crypto import parse_hmac_keyring, token_key_id
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from tests.unit.identity.test_keywrap_contract import FakeKms

_spec = importlib.util.spec_from_file_location("rewrap_pii", Path(__file__).resolve().parents[3] / "scripts/ops/rewrap_pii.py")
rewrap = importlib.util.module_from_spec(_spec)
sys.modules["rewrap_pii"] = rewrap
_spec.loader.exec_module(rewrap)

CITIZENS = [("Nguyen Van An", "001091234789", "0912345678"), ("Tran Thi Binh", "001091234790", "0987654321"),
            ("Le Van Cuong", "001091234791", "0901234567"), ("Pham Thi Dung", "001091234792", "0911111111")]


def _key() -> bytes:
    return os.urandom(32)


class Env:
    """Rows written under legacy local key k1 and HMAC h1; active cipher is KMS kms1 with k1 kept for reading."""

    def __init__(self, n=4):
        self.local = LocalKeyring({"k1": _key()})
        self.h1 = _key()
        legacy = PiiCipher(self.local, self.h1)
        self.rows = []
        for i, (name, cid, phone) in enumerate(CITIZENS[:n], start=1):
            self.rows.append({
                "id": i, "key_id": "k1", "citizen_id_hmac": legacy.citizen_id_hmac(cid),
                "full_name_enc": legacy.encrypt("full_name", name), "citizen_id_enc": legacy.encrypt("citizen_id", cid),
                "phone_enc": legacy.encrypt("phone", phone),
            })
        self.kms = FakeKms()
        wrapper = CompositeKeyWrapper(KmsKeyWrapper(self.kms, {"kms1": "alias/a"}), self.local)
        self.cipher = PiiCipher(wrapper, parse_hmac_keyring(
            f"h2:{__import__('base64').urlsafe_b64encode(_key()).decode()},h1:{__import__('base64').urlsafe_b64encode(self.h1).decode()}"))

    def plain(self, row):
        return (self.cipher.decrypt("full_name", row["full_name_enc"]), self.cipher.decrypt("citizen_id", row["citizen_id_enc"]),
                self.cipher.decrypt("phone", row["phone_enc"]))


class FakeStore:
    def __init__(self, rows, fail_after_batches=None):
        self.rows, self.batches, self.fail_after = rows, 0, fail_after_batches

    async def fetch(self, after_id, limit):
        return [dict(r) for r in self.rows if r["id"] > after_id][:limit]

    async def apply(self, changes):
        if self.fail_after is not None and self.batches >= self.fail_after:
            raise ConnectionError("database went away")
        self.batches += 1
        done = set()
        for old, new in changes:
            current = next(r for r in self.rows if r["id"] == old["id"])
            if all(current[k] == old[k] for k in ("key_id", "citizen_id_hmac", "full_name_enc", "citizen_id_enc", "phone_enc")):
                current.update(new)
                done.add(old["id"])
        return done


def run(env, store, **kw):
    return asyncio.run(rewrap.run(env.cipher, store, batch_size=2, **kw))


def test_dry_run_changes_nothing_and_counts_per_key_id():
    env = Env()
    before = json.dumps(env.rows, sort_keys=True)
    report = run(env, FakeStore(env.rows), recompute_hmac=True)
    assert json.dumps(env.rows, sort_keys=True) == before
    assert report.mode == "dry-run" and report.tokens_before == {"k1": 12} and report.rows_to_change == 4
    assert report.hmac_before == {"h1": 4} and report.rows_rewrapped == 0 and report.safe_to_remove == []
    assert env.kms.calls == 0


def test_apply_rewraps_keeps_plaintext_and_data_ciphertext():
    env = Env()
    plain = [env.plain(r) for r in env.rows]
    data_parts = [r["phone_enc"].split(".")[4:] for r in env.rows]
    report = run(env, FakeStore(env.rows), apply=True)
    assert report.rows_rewrapped == 4 and report.tokens_after == {"kms1": 12}
    assert all(token_key_id(r[c]) == "kms1" and r["key_id"] == "kms1" for r in env.rows
               for c in ("full_name_enc", "citizen_id_enc", "phone_enc"))
    assert [env.plain(r) for r in env.rows] == plain
    assert [r["phone_enc"].split(".")[4:] for r in env.rows] == data_parts
    assert report.safe_to_remove == ["k1"] and report.complete


def test_second_run_is_a_no_op():
    env = Env()
    run(env, FakeStore(env.rows), apply=True)
    snapshot = json.dumps(env.rows, sort_keys=True)
    again = run(env, FakeStore(env.rows), apply=True)
    assert again.rows_rewrapped == 0 and again.rows_to_change == 0 and json.dumps(env.rows, sort_keys=True) == snapshot


def test_interrupted_run_resumes_with_the_remainder():
    env = Env()
    with pytest.raises(ConnectionError):
        run(env, FakeStore(env.rows, fail_after_batches=1), apply=True)  # first batch (2 rows) lands, second fails
    assert [r["key_id"] for r in env.rows] == ["kms1", "kms1", "k1", "k1"]
    assert [env.plain(r)[0] for r in env.rows] == [c[0] for c in CITIZENS]  # still readable mid-way
    resumed = run(env, FakeStore(env.rows), apply=True)
    assert resumed.tokens_before == {"kms1": 6, "k1": 6} and resumed.rows_rewrapped == 2
    assert all(r["key_id"] == "kms1" for r in env.rows)


def test_after_id_resumes_and_does_not_claim_a_key_is_unused():
    env = Env()
    report = run(env, FakeStore(env.rows), apply=True, after_id=2)
    assert [r["key_id"] for r in env.rows] == ["k1", "k1", "kms1", "kms1"]
    assert report.safe_to_remove == []  # only part of the table was seen


def test_max_rows_bounds_a_run():
    env = Env()
    report = run(env, FakeStore(env.rows), apply=True, max_rows=2)
    assert report.rows_scanned == 2 and not report.complete and report.safe_to_remove == []


def test_unreadable_row_is_reported_and_blocks_key_removal():
    env = Env()
    env.rows[1]["phone_enc"] = ".".join(["v1", "zz"] + env.rows[1]["phone_enc"].split(".")[2:])  # unknown key id
    report = run(env, FakeStore(env.rows), apply=True)
    assert report.failed_rows == [2] and report.rows_rewrapped == 3
    assert report.tokens_after["zz"] == 1 and report.safe_to_remove == []
    assert env.rows[1]["key_id"] == "k1"  # a failed row is left untouched


def test_removing_the_old_key_fails_loudly_while_rows_reference_it():
    env = Env()
    without_old = PiiCipher(KmsKeyWrapper(env.kms, {"kms1": "alias/a"}), _key())
    with pytest.raises(ValueError):
        without_old.decrypt("phone", env.rows[0]["phone_enc"])
    report = run(env, FakeStore(env.rows), apply=False)
    assert report.safe_to_remove == []  # the dry run says the old key is still needed


def test_concurrent_change_is_a_conflict_not_an_overwrite():
    env = Env()

    class Racy(FakeStore):
        async def apply(self, changes):
            self.rows[0]["phone_enc"] = "changed-by-someone-else"  # row 1 moves after it was read
            return await super().apply(changes)

    report = run(env, Racy(env.rows), apply=True)
    assert report.conflicts == 1 and env.rows[0]["phone_enc"] == "changed-by-someone-else" and report.safe_to_remove == []


def test_recompute_hmac_moves_the_blind_index_and_lookup_still_works():
    env = Env()
    report = run(env, FakeStore(env.rows), apply=True, recompute_hmac=True)
    assert report.hmac_recomputed == 4 and report.hmac_after == {"h2": 4} and report.safe_to_remove_hmac == ["h1"]
    assert all(r["citizen_id_hmac"].startswith("h2:") for r in env.rows)
    assert env.rows[0]["citizen_id_hmac"] == env.cipher.citizen_id_hmacs("001091234789")[0]


def test_report_holds_no_personal_data_or_key_material():
    env = Env()
    report = run(env, FakeStore(env.rows), apply=True, recompute_hmac=True)
    blob = json.dumps(report.as_dict())
    for _, cid, phone in CITIZENS:
        assert cid not in blob and phone not in blob
    for r in env.rows:
        assert r["full_name_enc"] not in blob and r["citizen_id_hmac"] not in blob


def test_sql_store_on_sqlite_round_trip():
    env = Env()

    async def go():
        engine = create_async_engine("sqlite+aiosqlite://")
        async with engine.begin() as conn:
            await conn.execute(text(
                "CREATE TABLE applicant_identity (id INTEGER PRIMARY KEY, key_id TEXT, citizen_id_hmac TEXT, "
                "full_name_enc TEXT, citizen_id_enc TEXT, phone_enc TEXT, erased_at TEXT)"))
            for r in env.rows:
                await conn.execute(text(
                    "INSERT INTO applicant_identity (id, key_id, citizen_id_hmac, full_name_enc, citizen_id_enc, phone_enc) VALUES (:id, :key_id, :citizen_id_hmac, :full_name_enc, :citizen_id_enc, :phone_enc)"), r)
        store = rewrap.SqlStore(engine)
        dry = await rewrap.run(env.cipher, store, batch_size=3)
        mid = [dict(r) for r in await store.fetch(0, 10)]
        done = await rewrap.run(env.cipher, store, apply=True, recompute_hmac=True, batch_size=3)
        final = await store.fetch(0, 10)
        again = await rewrap.run(env.cipher, store, apply=True, recompute_hmac=True, batch_size=3)
        await engine.dispose()
        return dry, mid, done, final, again

    dry, mid, done, final, again = asyncio.run(go())
    assert mid == env.rows and dry.rows_to_change == 4
    assert done.rows_rewrapped == 4 and done.safe_to_remove == ["k1"] and done.safe_to_remove_hmac == ["h1"]
    assert [env.plain(r) for r in final] == [(n, c, p) for n, c, p in CITIZENS]
    assert again.rows_rewrapped == 0 and again.hmac_recomputed == 0


def test_audit_event_carries_counts_and_survives_the_sanitizer():
    from audit.writer import AuditEvent

    env = Env()
    report = run(env, FakeStore(env.rows), apply=True)
    event = AuditEvent(actor_sub="ops:x", actor_realm="service", actor_roles=("ops",), action="pii_rewrap",
                       resource_type="applicant_identity", resource_id=report.run_id, outcome="allowed",
                       details={"status": report.mode, "reason": json.dumps(report.as_dict())})
    assert event.details["status"] == "apply" and event.details["reason"]
