#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/../../../.."
chart=deploy/helm/agentihooks-swarm
release=old-volume
namespace=swarm-old-volume
full="$release-agentihooks-swarm"
claim="data-$full-redis-0"
swarm=(kubectl -n "$namespace")

fail() {
  printf '%s\n' "$1" >&2
  "${swarm[@]}" get pods -o wide >&2 || true
  "${swarm[@]}" logs "deployment/$full-controller" -c wait --tail 20 >&2 || true
  exit 1
}
gate() {
  "${swarm[@]}" exec -i "$full-ledger-0" -- env -u AGENTIHOOKS_SWARM_STORE_CREATE python - "$1" <<'GATE'
import sys

from scripts.inbox.record_client import GATE, ON_RECORDS, open_records
from scripts.storage.errors import StoreGone

records = open_records()
if sys.argv[1] == "open":
    records.provision()
    records.run(lambda step: step.put(GATE, ON_RECORDS.encode()))
try:
    print((records.get(GATE).value or b"nothing").decode())
except StoreGone as error:
    print(f"nothing, {error}")
GATE
}
volume() { "${swarm[@]}" get pvc "$claim" -o jsonpath='{.metadata.uid} {.metadata.resourceVersion} {.metadata.deletionTimestamp}'; }

kubectl create namespace "$namespace"
"${swarm[@]}" create -f - <<CLAIM
apiVersion: v1
kind: PersistentVolumeClaim
metadata:
  name: $claim
  labels: {app.kubernetes.io/instance: $release, app.kubernetes.io/component: redis}
spec:
  accessModes: [ReadWriteOnce]
  resources: {requests: {storage: 1Mi}}
CLAIM
before="$(volume)"
helm template "$release" "$chart" --namespace "$namespace" -f "$chart/ci/kind-values.yaml" \
  --set ledger.tls.secretName= --set hub.enabled=false | "${swarm[@]}" apply -f - >/dev/null
"${swarm[@]}" rollout status "statefulset/$release-nats" --timeout 3m
"${swarm[@]}" rollout status "statefulset/$full-ledger" --timeout 3m

refusal=""
for _ in {1..90}; do
  refusal="$("${swarm[@]}" logs "deployment/$full-controller" -c wait --tail 5 2>/dev/null || true)"
  [[ $refusal == *"$claim"* ]] && break
  if [[ "$(gate read)" == records ]]; then
    fail "the update opened an empty store while the volume claim $claim of the old Redis still exists"
  fi
  sleep 2
done
for text in "$claim" "release 2.17.1581" "scripts.inbox.records_move" "docs/getting-started/kubernetes-quick-start.md"; do
  [[ $refusal == *"$text"* ]] || fail "the start beside the old volume does not name $text: $refusal"
done
ended=""
for _ in {1..30}; do
  ended="$("${swarm[@]}" get pods -l app.kubernetes.io/component=controller \
    -o jsonpath='{.items[0].status.initContainerStatuses[0].state.terminated.exitCode}{.items[0].status.initContainerStatuses[0].lastState.terminated.exitCode}')"
  [[ -n $ended ]] && break
  sleep 1
done
[[ $ended == 1* ]] || fail "the start beside the old volume did not stop: $ended"
[[ "$(gate read)" == nothing* ]] || fail "the refused start left an open store"
printf 'the update stopped beside the old volume: %s\n' "$refusal"

[[ "$(gate open)" == records ]] || fail "the store did not open as the move opens it"
"${swarm[@]}" delete pod -l app.kubernetes.io/component=controller --wait=false
"${swarm[@]}" rollout status "deployment/$full-controller" --timeout 3m \
  || fail "the controller did not start on an open store beside the old volume"
after="$(volume)"
[[ $after == "$before" ]] || fail "the old volume claim changed: $before, then $after"
printf 'the controller started on the open store and the old volume claim is unchanged\n'
kubectl delete namespace "$namespace" --wait=false
