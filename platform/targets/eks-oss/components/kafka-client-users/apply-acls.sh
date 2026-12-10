#!/bin/bash
# Per-client SCRAM users and ACLs of the in-cluster broker (eks-oss prod, threat model T15). Runs in the broker pod next to the
# broker, on the loopback PLAINTEXT listener (principal ANONYMOUS, a super user); clients never reach that listener.
# Idempotent: kafka-configs --alter and kafka-acls --add can be repeated, and the loop re-applies every 5 minutes so a rotated
# password or a new topic contract needs no restart. Nothing here prints a password. No ACL grants "*": every topic and group
# is named, or is a prefix that belongs to one client.
set -u
BOOTSTRAP=127.0.0.1:9094
until kafka-broker-api-versions --bootstrap-server "$BOOTSTRAP" >/dev/null 2>&1; do sleep 5; done

scram_user() {  # name password
  kafka-configs --bootstrap-server "$BOOTSTRAP" --alter --entity-type users --entity-name "$1" \
    --add-config "SCRAM-SHA-512=[iterations=8192,password=$2]" >/dev/null 2>&1 && echo "scram user $1 applied" || echo "scram user $1 not applied, retrying"
}

allow() {  # user operations(comma separated) resource flags...
  local user=$1 ops=$2 args=() op
  shift 2
  for op in ${ops//,/ }; do args+=(--operation "$op"); done
  kafka-acls --bootstrap-server "$BOOTSTRAP" --add --allow-principal "User:$user" "${args[@]}" "$@" >/dev/null 2>&1 \
    && echo "acl $user $ops $*" || echo "acl $user $ops $* not applied, retrying"
}

while true; do
  # Knative KafkaSource and the two KafkaSinks of the scoring pipeline (namespace kserve, Secret knative-kafka-auth).
  scram_user "$SCORING_USER" "$SCORING_PASSWORD"
  allow "$SCORING_USER" Read,Describe --topic "$TOPIC_FEATURE_READY"
  allow "$SCORING_USER" Read --group knative-scoring-consumer
  allow "$SCORING_USER" Write,Describe --topic "$TOPIC_SCORING"
  allow "$SCORING_USER" Write,Describe --topic "$TOPIC_SCORING_DLQ"

  # Knative KafkaChannel behind the scoring Sequence (kafka-channel-config in knative-eventing): its own topics and groups only.
  scram_user "$CHANNEL_USER" "$CHANNEL_PASSWORD"
  allow "$CHANNEL_USER" Read,Write,Create,Delete,Describe,DescribeConfigs,Alter,AlterConfigs --topic knative-messaging-kafka.kserve. --resource-pattern-type prefixed
  allow "$CHANNEL_USER" Read,Delete,Describe --group kafka.kserve. --resource-pattern-type prefixed

  # Daily model monitoring CronJob: reads the scoring topic, assigns partitions itself and never commits.
  scram_user "$MONITORING_USER" "$MONITORING_PASSWORD"
  allow "$MONITORING_USER" Read,Describe --topic "$TOPIC_SCORING"
  allow "$MONITORING_USER" Read --group model-monitoring- --resource-pattern-type prefixed
  sleep 300
done
