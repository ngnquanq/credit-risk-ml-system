"""STS web identity: shape-valid unsigned JWT, with and without an OIDC provider."""
import base64, json, time, boto3
def b64(d): return base64.urlsafe_b64encode(json.dumps(d).encode()).rstrip(b"=").decode()
tok = b64({"alg": "RS256", "typ": "JWT"}) + "." + b64({"iss": "https://oidc.example/", "sub": "system:serviceaccount:ns:sa", "aud": "sts.amazonaws.com", "exp": int(time.time()) + 600}) + "." + "c2ln"
iam = boto3.client("iam"); anon = boto3.client("sts", aws_access_key_id="x", aws_secret_access_key="y")
def try_assume(label):
    try:
        c = anon.assume_role_with_web_identity(RoleArn="arn:aws:iam::000000000000:role/p0-web", RoleSessionName="p0-session", WebIdentityToken=tok)["Credentials"]
        s3 = boto3.client("s3", aws_access_key_id=c["AccessKeyId"], aws_secret_access_key=c["SecretAccessKey"], aws_session_token=c["SessionToken"])
        print(label, "-> PASS creds issued; s3.list_buckets:", len(s3.list_buckets()["Buckets"]))
    except Exception as e: print(label, "-> FAIL", type(e).__name__, str(e)[:220])
try_assume("no oidc provider")
try:
    print("create_open_id_connect_provider:", iam.create_open_id_connect_provider(Url="https://oidc.example/", ClientIDList=["sts.amazonaws.com"], ThumbprintList=["a"*40])["OpenIDConnectProviderArn"])
except Exception as e: print("create oidc provider FAIL", type(e).__name__, str(e)[:200])
try_assume("with oidc provider (unsigned token)")
