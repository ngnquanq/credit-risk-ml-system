# AWS Emulator image, built locally (AWS publishes no prebuilt image).
# Pin the version below; upgrade procedure is in README.md.
ARG EMULATOR_VERSION=1.0.757
ARG AL_IMAGE=public.ecr.aws/amazonlinux/amazonlinux:2023

FROM ${AL_IMAGE} AS fetch
ARG EMULATOR_VERSION
ARG SIGNING_FPR="98BCF336A3BE53B734E967C52E5BF49BD940F624"
RUN dnf install -y --allowerasing --setopt=install_weak_deps=0 gnupg2-full >/dev/null
WORKDIR /pkg
RUN set -eu; \
    base="https://downloads.aws.com/aws-emulator/packages/aws-emulator/LTS"; \
    f="aws-emulator-${EMULATOR_VERSION}-1-x86_64.rpm"; \
    curl -fsSLO "$base/$f"; curl -fsSLO "$base/$f.sig"; \
    curl -fsSLo key.asc https://downloads.aws.com/keys/gpg/current.asc; \
    gpg --import key.asc; \
    gpg --with-colons --fingerprint ssm-publishing@amazon.com | grep -q "^fpr:::::::::${SIGNING_FPR}:"; \
    gpg --verify "$f.sig" "$f"; \
    mv "$f" aws-emulator.rpm

FROM public.ecr.aws/amazonlinux/amazonlinux:2023-minimal
COPY --from=fetch /pkg/aws-emulator.rpm /tmp/aws-emulator.rpm
RUN rpm -i /tmp/aws-emulator.rpm && rm /tmp/aws-emulator.rpm \
    && mkdir -p /home/emulator && chown 1000 /home/emulator
USER 1000
ENV HOME=/home/emulator EMULATOR_BIND_ADDRESS=0.0.0.0 EMULATOR_TELEMETRY=off
ENTRYPOINT ["aws-emulator", "--telemetry", "off"]
