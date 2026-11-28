#!/usr/bin/env bash
# ECR push/pull via skopeo in a container; the host Docker daemon config is untouched.
# Run on the lab host after sourcing env.sh (EMU_IP exported).
set -uo pipefail
W=$(mktemp -d ~/crs-logs/p0/ecr.XXXXXX); chmod 700 "$W"; mkdir "$W/cfg" "$W/certs" "$W/img"
cp "$AWS_CA_BUNDLE" "$W/certs/ca.crt"
python - "$W/cfg/auth.json" <<'PY'
import boto3, json, sys
a = boto3.client("ecr").get_authorization_token()["authorizationData"][0]
ep = a["proxyEndpoint"].replace("https://", "")
open(sys.argv[1], "w").write(json.dumps({"auths": {ep: {"auth": a["authorizationToken"]}}}))
PY
chmod 600 "$W/cfg/auth.json"
SK="quay.io/skopeo/stable:v1.16.1"
REG="${EMU_IP}:9297"
run() { docker run --rm --network mlops -v "$W/cfg:/cfg:ro" -v "$W/certs:/certs:ro" -v "$W/img:/img" "$SK" "$@"; }
echo "-- push (copy busybox from Docker Hub to ECR)"
run copy --dest-authfile /cfg/auth.json --dest-cert-dir /certs docker://docker.io/library/busybox:1.36.1 "docker://$REG/p0/probe:v1" 2>&1 | tail -3
echo "-- list tags"; run list-tags --authfile /cfg/auth.json --cert-dir /certs "docker://$REG/p0/probe" 2>&1 | tail -4
echo "-- inspect digest"; run inspect --authfile /cfg/auth.json --cert-dir /certs --format '{{.Digest}} {{.Architecture}}' "docker://$REG/p0/probe:v1" 2>&1 | tail -2
echo "-- pull (copy to local dir)"; run copy --src-authfile /cfg/auth.json --src-cert-dir /certs "docker://$REG/p0/probe:v1" dir:/img/pulled 2>&1 | tail -2; du -sh "$W/img/pulled" 2>/dev/null | cut -f1
echo "-- describe via ECR API"; python - <<'PY'
import boto3
e = boto3.client("ecr"); print([(i.get("imageTags"), i.get("imageSizeInBytes")) for i in e.describe_images(repositoryName="p0/probe")["imageDetails"]])
PY
echo "-- immutable tag: second push of same tag with different content"
run copy --dest-authfile /cfg/auth.json --dest-cert-dir /certs docker://docker.io/library/alpine:3.20.3 "docker://$REG/p0/probe:v1" 2>&1 | tail -2
echo "-- tools check: Docker daemon (host) pull from this registry needs insecure-registries/CA; not changed"
rm -rf "$W"
