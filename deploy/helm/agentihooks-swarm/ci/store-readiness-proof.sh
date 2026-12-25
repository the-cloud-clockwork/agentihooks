#!/usr/bin/env bash
set -euo pipefail

release=$1
ledger_pod="$release-ledger-0"
nats_pod="$release-nats-0"
original="$(kubectl get pod "$nats_pod" -o jsonpath='{.metadata.uid}')"
image="$(kubectl get pod "$nats_pod" -o jsonpath='{.spec.containers[0].image}')"
patch="$(python3 -c 'import json, sys; print(json.dumps({"spec": {"template": {"spec": {"initContainers": [{"name": "startup-delay", "image": sys.argv[1], "command": ["sh", "-c", "sleep 15"]}]}}}}))' "$image")"
kubectl patch statefulset "$release-nats" --type=strategic -p "$patch"
kubectl delete pod "$nats_pod" --grace-period=5 --wait=false --ignore-not-found
replaced=""
for _ in {1..60}; do
  current="$(kubectl get pod "$nats_pod" --ignore-not-found -o jsonpath='{.metadata.uid}')"
  if [[ -n $current && $current != "$original" ]]; then
    replaced=yes
    break
  fi
  sleep 1
done
if [[ -z $replaced ]]; then
  printf 'the NATS delay plant never replaced its pod\n' >&2
  exit 1
fi
kubectl exec -i "$ledger_pod" -- env -u AGENTIHOOKS_SWARM_STORE_CREATE python - <<'READY'
import time

from scripts.swarm.store import Unreachable, connect

started = time.monotonic()
deadline = started + 90
failures = 0
while True:
    try:
        connect().slugs()
        break
    except Unreachable as error:
        failures += 1
        if time.monotonic() >= deadline:
            raise SystemExit(f"NATS did not answer the ledger within ninety seconds: {error}") from None
        time.sleep(1)
assert failures, "the NATS delay plant never made the store unavailable to the ledger"
print(f"store readiness waited through the planted delay: {failures} failed tries, {time.monotonic() - started:.1f}s")
READY
kubectl rollout status statefulset "$release-nats" --timeout 2m
