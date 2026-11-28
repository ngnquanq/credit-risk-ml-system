"""KMS restart question. Usage: probe_kms_restart.py before|after STATE_FILE"""
import json, sys, boto3
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding

phase, state = sys.argv[1], sys.argv[2]
kms = boto3.client("kms")
MATERIAL = bytes.fromhex("11" * 32)  # fixed test material, not a secret

def make_external_key():
    k = kms.create_key(Origin="EXTERNAL", Description="p0-kek")["KeyMetadata"]["KeyId"]
    p = kms.get_parameters_for_import(KeyId=k, WrappingAlgorithm="RSAES_OAEP_SHA_256", WrappingKeySpec="RSA_2048")
    pub = serialization.load_der_public_key(p["PublicKey"])
    w = pub.encrypt(MATERIAL, padding.OAEP(mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(), label=None))
    kms.import_key_material(KeyId=k, ImportToken=p["ImportToken"], EncryptedKeyMaterial=w, ExpirationModel="KEY_MATERIAL_DOES_NOT_EXPIRE")
    return k

if phase == "before":
    k = make_external_key()
    kms.create_alias(AliasName="alias/kek", TargetKeyId=k)
    ct = kms.encrypt(KeyId="alias/kek", Plaintext=b"pii-before-restart")["CiphertextBlob"]
    json.dump({"key": k, "ct": ct.hex()}, open(state, "w"))
    print("before: key", k, "ct_len", len(ct), "decrypt_ok", kms.decrypt(CiphertextBlob=ct)["Plaintext"])
else:
    s = json.load(open(state)); ct = bytes.fromhex(s["ct"])
    print("after restart: old key still described?", end=" ")
    try: kms.describe_key(KeyId=s["key"]); print("yes")
    except Exception as e: print("no:", type(e).__name__)
    k2 = make_external_key()
    try: kms.create_alias(AliasName="alias/kek", TargetKeyId=k2); print("alias recreated -> new key", k2, "same id as old:", k2 == s["key"])
    except Exception as e: print("alias:", e)
    for label, kw in (("decrypt(ct) no KeyId", {}), ("decrypt(ct, KeyId=new key)", {"KeyId": k2}), ("decrypt(ct, KeyId=alias/kek)", {"KeyId": "alias/kek"})):
        try: print(label, "->", kms.decrypt(CiphertextBlob=ct, **kw)["Plaintext"])
        except Exception as e: print(label, "-> FAIL", type(e).__name__, str(e)[:160])
    ct2 = kms.encrypt(KeyId="alias/kek", Plaintext=b"x")["CiphertextBlob"]
    print("new ct decrypts:", kms.decrypt(CiphertextBlob=ct2)["Plaintext"])
