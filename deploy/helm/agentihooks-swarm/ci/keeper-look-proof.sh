#!/usr/bin/env bash
set -euo pipefail

release=$1
pod="$release-stream-keeper-0"
log=""
for _ in {1..60}; do
  log="$(kubectl logs "$pod" -c stream-keeper)"
  [[ $log == *'"step": "first look"'* ]] && break
  sleep 1
done
restarts="$(kubectl get pod "$pod" -o jsonpath='{.status.containerStatuses[0].restartCount}')"
if [[ $log != *'"step": "started", "look_only": true'* || $log != *'"step": "first look"'* || $log == *'look failed'* || $restarts != 0 ]]; then
  printf 'the stream keeper did not look at the message server: %s restarts\n%s\n' "$restarts" "$log" >&2
  exit 1
fi
printf 'the stream keeper runs on the chart image, only looks and read the message server\n'
