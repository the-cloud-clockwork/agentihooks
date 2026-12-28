#!/usr/bin/env bash
set -euo pipefail

image="$1"
out="$2"
name=proof-agentihooks-swarm-worker-hive
one="$name-1"
zero="$name-0"
node="$(kubectl get nodes -o jsonpath='{.items[0].metadata.name}')"
source deploy/worker/masters-proof.sh

render() {
  helm template proof deploy/helm/agentihooks-swarm --show-only "templates/$1.yaml" \
    --set hiveOnly=true \
    --set workers.replicas=1 --set workers.members=2 --set workers.maxAgents=2 \
    --set "workers.image.repository=${image%:*}" --set workers.image.pullPolicy=IfNotPresent \
    --set workers.credentialSecret.name=hive-member --set workers.credentialSecret.key=credential \
    --set workers.caSecret.name=hive-tls --set workers.caSecret.key=cert.pem \
    --set "workers.node=$node" --set hiveStorage.image=mirror.gcr.io/library/alpine:3.20 \
    --set hiveStorage.default.homes=/var/lib/two-pods/homes --set hiveStorage.default.tmp=/var/lib/two-pods/tmp \
    --set workers.rollout.enabled=true --set workers.rollout.drainSeconds=60 \
    --set workers.rollout.startProbeSeconds=10 --set workers.rollout.coolOffSeconds=0 "${masters_values[@]}" "${@:2}"
}
only() {
  python3 -c '
import re, sys
documents = re.split(r"^---$", sys.stdin.read(), flags=re.M)
jobs = {d for d in documents if re.search(r"^kind: Job$", d, re.M)}
named = [d for d in documents if (found := re.search(r"^  name: (\S+)$", d, re.M)) and found[1].endswith(sys.argv[2])]
print("---".join(d for d in named if (d in jobs) == (sys.argv[1] == "job")))
' "$1" "${2:-}"
}
hive() { render worker-hive "$@" | only rest | kubectl apply -f -; }
hook() {
  render hive-rollout | only job "-$1" | kubectl apply -f -
  if ! kubectl wait --for=condition=complete "job/proof-agentihooks-swarm-rollout-$1" --timeout=120s; then
    kubectl logs "job/proof-agentihooks-swarm-rollout-$1" >&2 || true
    return 1
  fi
}
lease() { kubectl get lease agentihooks-hive-rollout -o jsonpath="$1"; }
generation() { kubectl get deployment "$name" -o jsonpath='{.metadata.generation}'; }
uid() { kubectl get pod "$1" -o jsonpath='{.metadata.uid}'; }
ready() { kubectl get pod "$1" -o jsonpath='{.status.conditions[?(@.type=="Ready")].status}'; }
revision() { kubectl get pod "$1" -o jsonpath='{.metadata.labels.controller-revision-hash}'; }
serve() {
  if ! kubectl rollout status "statefulset/$name" --timeout=240s; then
    kubectl get pods -o wide >&2
    kubectl logs "$one" -c worker-hive --tail=60 >&2 || true
    kubectl logs "$one" -c masters --tail=60 >&2 || true
    return 1
  fi
}
evict() {
  printf '{"apiVersion":"policy/v1","kind":"Eviction","metadata":{"name":"%s","namespace":"default"}}' "$1" \
    | kubectl create --raw "/api/v1/namespaces/default/pods/$1/eviction" -f - 2>&1
}
refused() {
  local answer
  if answer="$(evict "$zero")"; then
    echo "the eviction of $zero passed while $one was down" >&2
    return 1
  fi
  if ! grep -q 'disruption budget' <<< "$answer"; then
    echo "$answer" >&2
    return 1
  fi
}
record() {
  for _ in {1..600}; do
    kubectl get pods -l app.kubernetes.io/component=worker-hive \
      -o jsonpath='{range .items[*]}{.metadata.name},{.metadata.uid},{.metadata.labels.controller-revision-hash},{.status.conditions[?(@.type=="Ready")].status},{.metadata.deletionTimestamp} {end}{"\n"}' || true
    sleep 1
  done > "$1"
}
ordered() {
  python3 - "$1" "$zero" "$one" <<'PY'
import sys

path, zero, one = sys.argv[1:]
rows = [{pod.split(",")[0]: pod.split(",")[1:] for pod in line.split()} for line in open(path) if line.strip()]
assert rows and all(any(pod[2:] == ["True", ""] for pod in row.values()) for row in rows), "a reading showed no serving pod"
first, last = rows[0], rows[-1]
assert last[zero][1] == last[one][1] != first[one][1], (first, last)
led = next(i for i, row in enumerate(rows) if one in row and row[one][1] == last[one][1] and row[one][2:] == ["True", ""])
left = next(i for i, row in enumerate(rows) if zero not in row or row[zero] != first[zero])
assert led <= left, f"pod 0 left at reading {left}, before pod 1 was ready on the new revision at reading {led}"
print(f"{len(rows)} readings: pod 1 ready on the new revision at {led}, pod 0 left at {left}, one pod serving in each")
PY
}
folders() {
  kubectl exec "$1" -c worker-hive -- python3 -c "$2"
}

moving=(--set workers.firstMember=1 --set workers.keepDeployment=true)
kubectl delete job/proof-agentihooks-swarm-storage --ignore-not-found --wait=true
render worker-hive "${moving[@]}" | only job | kubectl apply -f -
kubectl wait --for=condition=complete job/proof-agentihooks-swarm-storage --timeout=90s
render hive-rollout | only rest | kubectl apply -f -

hive --set workers.members=1
kubectl rollout status "deployment/$name" --timeout=240s
old="$(kubectl get pods -l app.kubernetes.io/component=worker-hive -o jsonpath='{.items[0].metadata.name}')"
written="$(generation)"
hive "${moving[@]}" | tee "$out/beside.txt"
grep -q "^deployment.apps/$name " "$out/beside.txt"
serve
if [[ "$(generation)" != "$written" ]]; then
  echo "the move changed the Deployment, so its pod restarts" >&2
  exit 1
fi
[[ "$(ready "$old")" == True && "$(ready "$one")" == True ]]
echo "pod 1 joined beside the Deployment pod $old" | tee "$out/two-pods.txt"
alone="$(render worker-hive --set workers.firstMember=1)"
if grep -qx 'kind: Deployment' <<< "$alone"; then
  echo 'the chart still renders the Deployment once keepDeployment is off' >&2
  exit 1
fi
kubectl delete "deployment/$name" --wait=false
kubectl wait --for=delete "pod/$old" --timeout=120s
[[ "$(ready "$one")" == True ]]
hive
serve
[[ "$(ready "$zero")" == True && "$(ready "$one")" == True ]]
echo 'the Deployment left and pod 0 joined, with pod 1 ready' | tee -a "$out/two-pods.txt"

for pod in "$zero" "$one"; do
  prove_container_homes "$pod" "$image" "$out"
  folders "$pod" 'import pathlib, socket; [p.joinpath("owner").write_text(socket.gethostname()) for p in (pathlib.Path.home(), pathlib.Path("/tmp"))]'
done
own='import pathlib, socket; assert {p.joinpath("owner").read_text() for p in (pathlib.Path.home(), pathlib.Path("/tmp"))} == {socket.gethostname()}'
folders "$zero" "$own"
folders "$one" "$own"
echo 'each pod keeps its own home and tmp folder' | tee -a "$out/two-pods.txt"

hook acquire
[[ "$(lease '{.spec.holderIdentity} {.spec.leaseDurationSeconds}')" == 'default/proof 5400' ]]
record "$out/ordered-update.txt" &
recorder=$!
trap 'kill "$recorder" 2>/dev/null || true' EXIT
sleep 3
hive --set workers.worktreeStaleDays=6
serve
sleep 3
kill "$recorder"
ordered "$out/ordered-update.txt" | tee -a "$out/two-pods.txt"
folders "$one" "$own"
for pod in "$zero" "$one"; do
  kubectl exec "$pod" -c masters -- bash -ec 'test "$(cat "$HOME/proof-private")" = private; test "$(cat /tmp/proof-home)" = "$HOME"'
done
hook release
[[ -z "$(lease '{.spec.holderIdentity}')" ]]
echo 'the rollout hooks held the lease for 5400 seconds and freed it once both pods served' | tee -a "$out/two-pods.txt"

kept="$(uid "$zero")"
evicted="$(uid "$one")"
evict "$one"
refused
echo 'the first eviction passed and the second was refused by the disruption budget' | tee -a "$out/two-pods.txt"
for _ in {1..90}; do
  now="$(uid "$one" 2>/dev/null || true)"
  [[ -n "$now" && "$now" != "$evicted" ]] && break
  sleep 1
done
kubectl wait --for=condition=Ready "pod/$one" --timeout=180s
[[ "$(uid "$zero")" == "$kept" ]]

good="$(revision "$zero")"
hive --set workers.worktreeStaleDays=6 --set workers.image.tag=broken
for _ in {1..120}; do
  [[ "$(revision "$one" 2>/dev/null || true)" != "$good" && "$(ready "$one" 2>/dev/null || true)" == False ]] && break
  sleep 1
done
sleep 30
[[ "$(ready "$one")" == False && "$(revision "$one")" != "$good" ]]
[[ "$(uid "$zero") $(ready "$zero") $(revision "$zero")" == "$kept True $good" ]]
refused
echo 'a broken pod 1 left pod 0 serving on the old release, and its eviction was refused' | tee -a "$out/two-pods.txt"
hive --set workers.worktreeStaleDays=6
serve
[[ "$(revision "$one")" == "$good" && "$(ready "$one")" == True && "$(uid "$zero")" == "$kept" ]]
echo 'the revert brought pod 1 back with no delete by hand and pod 0 never restarted' | tee -a "$out/two-pods.txt"
