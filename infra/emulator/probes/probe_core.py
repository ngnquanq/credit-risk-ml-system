"""S3, KMS, Secrets Manager, STS probes against the emulator. Prints PASS/FAIL per step, never secrets."""
import io, os
import boto3, requests
from botocore.config import Config

results = []
def step(name):
    def deco(fn):
        try:
            out = fn()
            results.append((name, "PASS", out))
        except Exception as e:  # noqa
            results.append((name, "FAIL", f"{type(e).__name__}: {str(e)[:300]}"))
        print(*results[-1], flush=True)
    return deco

cfg = Config(signature_version="s3v4", s3={"addressing_style": "path"})
s3 = boto3.client("s3", config=cfg)
kms = boto3.client("kms")
sm = boto3.client("secretsmanager")
sts = boto3.client("sts")
B = "p0-bucket"

@step("sts.get_caller_identity")
def _(): return sts.get_caller_identity()["Arn"]

@step("s3.create_bucket")
def _(): s3.create_bucket(Bucket=B); return "ok"
@step("s3.put/get/list/head")
def _():
    s3.put_object(Bucket=B, Key="a/b.txt", Body=b"hello")
    g = s3.get_object(Bucket=B, Key="a/b.txt")["Body"].read()
    l = [o["Key"] for o in s3.list_objects_v2(Bucket=B, Prefix="a/")["Contents"]]
    h = s3.head_object(Bucket=B, Key="a/b.txt")["ContentLength"]
    return f"get={g} list={l} head={h}"
ca = os.environ["AWS_CA_BUNDLE"]
@step("s3.presigned_get (requests with CA)")
def _():
    url = s3.generate_presigned_url("get_object", Params={"Bucket": B, "Key": "a/b.txt"}, ExpiresIn=60)
    r = requests.get(url, verify=ca); return f"{r.status_code} {r.content[:10]} host={url.split('/')[2]}"
@step("s3.presigned_post (requests with CA)")
def _():
    p = s3.generate_presigned_post(B, "up/doc.bin", Fields={"Content-Type": "application/pdf"},
        Conditions=[["content-length-range", 1, 1000], {"Content-Type": "application/pdf"}], ExpiresIn=60)
    r = requests.post(p["url"], data=p["fields"], files={"file": ("doc.bin", b"x" * 100)}, verify=ca)
    ok = s3.get_object(Bucket=B, Key="up/doc.bin")["ContentLength"]
    return f"post={r.status_code} stored_len={ok}"
@step("s3.presigned_post size violation rejected")
def _():
    p = s3.generate_presigned_post(B, "up/big.bin", Conditions=[["content-length-range", 1, 10]], ExpiresIn=60)
    r = requests.post(p["url"], data=p["fields"], files={"file": ("big.bin", b"x" * 100)}, verify=ca)
    return f"status={r.status_code} (expect 4xx)" if r.status_code >= 400 else f"NOT ENFORCED status={r.status_code}"
@step("s3.presigned_put")
def _():
    url = s3.generate_presigned_url("put_object", Params={"Bucket": B, "Key": "put.bin"}, ExpiresIn=60)
    r = requests.put(url, data=b"zz", verify=ca); return r.status_code
@step("s3.multipart")
def _():
    mp = s3.create_multipart_upload(Bucket=B, Key="mp.bin")
    parts = []
    for i in (1, 2):
        e = s3.upload_part(Bucket=B, Key="mp.bin", UploadId=mp["UploadId"], PartNumber=i, Body=b"a" * (5 * 1024 * 1024))["ETag"]
        parts.append({"ETag": e, "PartNumber": i})
    s3.complete_multipart_upload(Bucket=B, Key="mp.bin", UploadId=mp["UploadId"], MultipartUpload={"Parts": parts})
    return s3.head_object(Bucket=B, Key="mp.bin")["ContentLength"]
@step("s3.versioning+lifecycle+encryption config")
def _():
    s3.put_bucket_versioning(Bucket=B, VersioningConfiguration={"Status": "Enabled"})
    s3.put_bucket_encryption(Bucket=B, ServerSideEncryptionConfiguration={"Rules": [{"ApplyServerSideEncryptionByDefault": {"SSEAlgorithm": "AES256"}}]})
    return s3.get_bucket_versioning(Bucket=B).get("Status")
@step("s3.delete_object")
def _(): s3.delete_object(Bucket=B, Key="a/b.txt"); return "ok"

@step("minio-py put/get/presigned")
def _():
    from minio import Minio
    import urllib3
    http = urllib3.PoolManager(cert_reqs="CERT_REQUIRED", ca_certs=ca)
    import configparser
    c = configparser.ConfigParser(); c.read(os.environ["AWS_SHARED_CREDENTIALS_FILE"])
    d = c["default"]
    m = Minio(os.environ["EMU_IP"] + ":9297", access_key=d["aws_access_key_id"], secret_key=d["aws_secret_access_key"], secure=True, http_client=http, region="us-east-1")
    m.put_object(B, "minio.txt", io.BytesIO(b"abc"), 3)
    got = m.get_object(B, "minio.txt").read()
    pu = m.presigned_put_object(B, "minio-put.txt")
    r = requests.put(pu, data=b"q", verify=ca)
    pp = m.presigned_post_policy
    return f"get={got} presigned_put={r.status_code} bucket_exists={m.bucket_exists(B)}"

# KMS
@step("kms.create_key/generate_data_key/encrypt/decrypt")
def _():
    k = kms.create_key(Description="p0")["KeyMetadata"]["KeyId"]
    kms.create_alias(AliasName="alias/p0", TargetKeyId=k)
    dk = kms.generate_data_key(KeyId="alias/p0", KeySpec="AES_256")
    pt = kms.decrypt(CiphertextBlob=dk["CiphertextBlob"])["Plaintext"]
    ct = kms.encrypt(KeyId=k, Plaintext=b"pii", EncryptionContext={"app": "x"})["CiphertextBlob"]
    back = kms.decrypt(CiphertextBlob=ct, EncryptionContext={"app": "x"})["Plaintext"]
    try:
        kms.decrypt(CiphertextBlob=ct, EncryptionContext={"app": "WRONG"}); ctx = "context NOT enforced"
    except Exception as e: ctx = "context enforced"
    return f"dk_match={pt==dk['Plaintext']} roundtrip={back} {ctx} ct_len={len(ct)} blob_prefix_is_keyid={k.encode() in ct}"
@step("kms.rotation (enable, rotate_on_demand)")
def _():
    k = kms.describe_key(KeyId="alias/p0")["KeyMetadata"]["KeyId"]
    kms.enable_key_rotation(KeyId=k)
    s = kms.get_key_rotation_status(KeyId=k)["KeyRotationEnabled"]
    try:
        ct = kms.encrypt(KeyId=k, Plaintext=b"before")["CiphertextBlob"]
        kms.rotate_key_on_demand(KeyId=k)
        after = kms.decrypt(CiphertextBlob=ct)["Plaintext"]
        return f"enabled={s} on_demand=ok old_ct_decrypts={after}"
    except Exception as e: return f"enabled={s} on_demand_fail={type(e).__name__}: {str(e)[:150]}"
@step("kms.import_key_material (EXTERNAL)")
def _():
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import padding
    k = kms.create_key(Origin="EXTERNAL", Description="p0-ext")["KeyMetadata"]["KeyId"]
    p = kms.get_parameters_for_import(KeyId=k, WrappingAlgorithm="RSAES_OAEP_SHA_256", WrappingKeySpec="RSA_2048")
    pub = serialization.load_der_public_key(p["PublicKey"])
    mat = b"\x11" * 32
    wrapped = pub.encrypt(mat, padding.OAEP(mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(), label=None))
    kms.import_key_material(KeyId=k, ImportToken=p["ImportToken"], EncryptedKeyMaterial=wrapped, ExpirationModel="KEY_MATERIAL_DOES_NOT_EXPIRE")
    ct = kms.encrypt(KeyId=k, Plaintext=b"ext")["CiphertextBlob"]
    return f"key={k} state={kms.describe_key(KeyId=k)['KeyMetadata']['KeyState']} rt={kms.decrypt(CiphertextBlob=ct)['Plaintext']}"

# Secrets Manager
@step("secretsmanager.create/get/put/versions")
def _():
    sm.create_secret(Name="p0/db", SecretString="v1")
    sm.put_secret_value(SecretId="p0/db", SecretString="v2")
    cur = sm.get_secret_value(SecretId="p0/db")["SecretString"]
    prev = sm.get_secret_value(SecretId="p0/db", VersionStage="AWSPREVIOUS")["SecretString"]
    return f"current={cur} previous={prev}"
@step("secretsmanager.rotate_secret (no lambda)")
def _():
    try:
        r = sm.rotate_secret(SecretId="p0/db", RotationLambdaARN="arn:aws:lambda:us-east-1:000000000000:function:x", RotationRules={"AutomaticallyAfterDays": 30})
        return f"accepted {list(r)}"
    except Exception as e: return f"{type(e).__name__}: {str(e)[:200]}"
@step("secretsmanager.list/tag/describe/delete")
def _():
    sm.tag_resource(SecretId="p0/db", Tags=[{"Key": "a", "Value": "b"}])
    n = len(sm.list_secrets()["SecretList"])
    sm.delete_secret(SecretId="p0/db", ForceDeleteWithoutRecovery=True)
    return f"listed={n} deleted"

# STS web identity
@step("sts.assume_role_with_web_identity (dummy token) -> S3")
def _():
    iam = boto3.client("iam")
    iam.create_role(RoleName="p0-web", AssumeRolePolicyDocument='{"Version":"2012-10-17","Statement":[{"Effect":"Allow","Principal":{"Federated":"arn:aws:iam::000000000000:oidc-provider/x"},"Action":"sts:AssumeRoleWithWebIdentity"}]}')
    anon = boto3.client("sts", aws_access_key_id="x", aws_secret_access_key="y")
    r = anon.assume_role_with_web_identity(RoleArn="arn:aws:iam::000000000000:role/p0-web", RoleSessionName="p0-session", WebIdentityToken="dummy.jwt.token")
    c = r["Credentials"]
    s32 = boto3.client("s3", aws_access_key_id=c["AccessKeyId"], aws_secret_access_key=c["SecretAccessKey"], aws_session_token=c["SessionToken"], config=cfg)
    return f"assumed={r['AssumedRoleUser']['Arn']} s3_list_ok={len(s32.list_buckets()['Buckets'])}"
@step("sts.assume_role")
def _():
    r = sts.assume_role(RoleArn="arn:aws:iam::000000000000:role/p0-web", RoleSessionName="p0-session"); return r["AssumedRoleUser"]["Arn"]

print("SUMMARY", sum(1 for r in results if r[1]=="PASS"), "pass", sum(1 for r in results if r[1]=="FAIL"), "fail")
