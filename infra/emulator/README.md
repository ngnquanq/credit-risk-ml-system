# AWS Emulator on the lab

Local AWS Emulator used as the test environment for the AWS targets. AWS publishes no prebuilt image, so it is built
here from the documented package. Compatibility results: `docs/03-handoff/aws-emulator-compatibility.md`.

## Build

```
docker build -t crs/aws-emulator:1.0.757 --build-arg EMULATOR_VERSION=1.0.757 infra/emulator
```

The build downloads `aws-emulator-<version>-1-x86_64.rpm` and its `.sig` from `downloads.aws.com`, imports the AWS
publishing key and fails unless the key fingerprint is `98BC F336 A3BE 53B7 34E9 67C5 2E5B F49B D940 F624` and the
signature is good. Build on the host Docker daemon, never push the image anywhere.

## Run

`infra/emulator/run.sh start|stop|status|ca` manages the local emulator container on the Minikube network (`mlops`) at a fixed IP
(`192.168.49.50`, port 9297, resource endpoints 9298-9330), memory limit 3g, no published host ports, telemetry off.
`start` creates the container if it is not running; `stop` removes it; `status` reports whether it is running and its
current resource use. Starting after a stop creates a fresh emulator instance. This endpoint is reachable by workloads
on that Docker network and is not published on a host port. It is a local test service, not a durable AWS account or
shared environment.

The state directory `~/crs-logs/p0/emulator-home` (mode 700) is mounted from the host and holds `9297/ca.pem` and
`9297/emulator_credentials`. Those client files persist across container removal, but AWS resources created inside the
emulator are in memory and do not persist: stopping and starting it again loses resources, keys, and secrets. Reapply
the Terraform configuration to recreate them. `run.sh ca` copies the persisted CA to `~/crs-logs/p0/emulator-ca.pem`.
Do not `chmod` the state directory with a glob.

Client environment (see `probes/env.sh`): `AWS_ENDPOINT_URL=https://192.168.49.50:9297`,
`AWS_CA_BUNDLE=<ca.pem>`, `AWS_SHARED_CREDENTIALS_FILE=<emulator_credentials>`, `AWS_DEFAULT_REGION=us-east-1`.
Pods get the CA from a ConfigMap and the credentials from a Secret built from those two files.

Everything lives in memory. Restarting the emulator deletes every resource, key and secret; Terraform notices the
missing resources on the next plan and recreates them.

## Upgrade

1. List versions: `curl -s https://downloads.aws.com/aws-emulator/packages/aws-emulator/LTS/versions.json`.
2. Change `EMULATOR_VERSION` in the Dockerfile and the image tag in `run.sh` (a unit test checks they match).
3. Rebuild, run the probes in `probes/` and `infra/terraform/probe`, compare with the matrix, update the document.

## Probes

`probes/` has the scripts behind the compatibility matrix (`probe_core.py`, `probe_kms_restart.py`, `probe_sts.py`,
`probe_msk.py`, `probe_msk_scram.py`, `probe_kafka_python.py`, `probe_flink.py`, `probe_redis.py`, `probe_ecr.sh`,
`make_dummy_model.py`, `probe_triton_http.py`, `probe_edge.py`, `probe_ops.py`) and the pod manifests for the in-cluster runs. Python versions are pinned
in `probes/requirements.txt`. `infra/terraform/probe` applies one small resource per service.
