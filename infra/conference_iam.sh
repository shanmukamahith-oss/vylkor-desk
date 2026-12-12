#!/usr/bin/env bash
# Each cross-worker room leases one of 24 topics in Firestore. Each topic
# delivers only to its two direction-filtered subscriptions. No idle worker.
ensure_conference() {
  local existing_topics existing_subscriptions slot pid
  existing_topics="$(cloud pubsub topics list --format='value(name.basename())')"
  existing_subscriptions="$(cloud pubsub subscriptions list --format='value(name.basename())')"
  ensure_voice_lane() {
    local lane="$1" topic="vylkor-human-conference-$1" sub direction
    if ! grep -Fxq "$topic" <<< "$existing_topics"; then
      cloud pubsub topics create "$topic" --message-storage-policy-allowed-regions=asia-south1 --format=none
    fi
    cloud pubsub topics add-iam-policy-binding "$topic" --member="serviceAccount:$runtime" --role=roles/pubsub.publisher --format=none
    for direction in customer operator; do
      sub="vylkor-voice-lane-$lane-$direction"
      if ! grep -Fxq "$sub" <<< "$existing_subscriptions"; then
        cloud pubsub subscriptions create "$sub" --topic="$topic" --message-filter="attributes.side = \"$direction\"" \
          --expiration-period=never --message-retention-duration=10m --ack-deadline=10 --format=none
      fi
      cloud pubsub subscriptions add-iam-policy-binding "$sub" --member="serviceAccount:$runtime" --role=roles/pubsub.subscriber --format=none
    done
  }
  local -a workers=()
  for slot in $(seq -w 0 23); do
    ensure_voice_lane "$slot" &
    workers+=("$!")
    if (( ${#workers[@]} == 4 )); then
      for pid in "${workers[@]}"; do wait "$pid"; done
      workers=()
    fi
  done
  for pid in "${workers[@]}"; do wait "$pid"; done
}
