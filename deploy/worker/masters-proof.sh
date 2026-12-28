#!/usr/bin/env bash
set -euo pipefail

masters_values=(
  --set workers.masters.enabled=true
  --set workers.masters.credentialSecret.name=hive-masters-member
  --set workers.masters.credentialSecret.key=credential
  --set workers.masters.caSecret.name=hive-masters-tls
  --set workers.masters.caSecret.key=cert.pem
  --set workers.masters.drainSeconds=60
  --set "workers.masters.baseMemoryMi=${HIVE_MASTERS_BASE_MEMORY_MI:-850}"
)

prove_container_homes() {
  local pod="$1" image="$2" out="$3" container uid other name
  for container in worker-hive masters; do
    uid=10001
    [[ "$container" != masters ]] || uid=10002
    [[ "$(kubectl exec "$pod" -c "$container" -- id -u)" == "$uid" ]]
    kubectl exec "$pod" -c "$container" -- bash -ec 'umask 077; printf private > "$HOME/proof-private"; test "$(stat -c %a "$HOME/proof-private")" = 600; printf "%s\n" "$HOME" > /tmp/proof-home'
  done
  for container in worker-hive masters; do
    uid=10001
    [[ "$container" != masters ]] || uid=10002
    other=masters
    [[ "$container" != masters ]] || other=worker-hive
    name="$(python3 -c 'import uuid; print("home-denied-" + uuid.uuid4().hex[:12])')"
    kubectl get pod "$pod" -o json | python3 -c '
import json, sys
pod = json.load(sys.stdin)
name, image, other, uid = sys.argv[1:]
container = next(c for c in pod["spec"]["containers"] if c["name"] == other)
mount = next(m for m in container["volumeMounts"] if m["mountPath"].startswith("/home/"))
volume = next(v for v in pod["spec"]["volumes"] if v["name"] == mount["name"])
path = volume["hostPath"]["path"]
subpath = mount.get("subPathExpr", "").replace("$(SWARM_HIVE_ID)", pod["metadata"]["name"])
if subpath:
    path += "/" + subpath
check = {"name": "check", "image": image, "command": ["bash", "-ec", "if cat /other/proof-private >/dev/null 2>&1; then exit 1; fi"],
         "securityContext": {"runAsUser": int(uid), "runAsGroup": int(uid), "runAsNonRoot": True,
                             "allowPrivilegeEscalation": False, "capabilities": {"drop": ["ALL"]}},
         "volumeMounts": [{"name": "other", "mountPath": "/other", "readOnly": True}]}
spec = {"restartPolicy": "Never", "automountServiceAccountToken": False, "nodeName": pod["spec"]["nodeName"],
        "containers": [check], "volumes": [{"name": "other", "hostPath": {"path": path, "type": "Directory"}}]}
print(json.dumps({"apiVersion": "v1", "kind": "Pod", "metadata": {"name": name}, "spec": spec}))
' "$name" "$image" "$other" "$uid" | kubectl apply -f -
    kubectl wait --for=jsonpath='{.status.phase}'=Succeeded "pod/$name" --timeout=90s
    kubectl delete "pod/$name" --wait=false
    printf '%s: %s uid %s cannot read the other home private file\n' "$pod" "$container" "$uid" | tee -a "$out/masters-isolation.txt"
  done
}

measure_masters_base() {
  local pod="$1" out="$2" sample current peak=0
  for sample in {1..12}; do
    current="$(kubectl exec "$pod" -c masters -- cat /sys/fs/cgroup/memory.current)"
    [[ "$current" =~ ^[0-9]+$ ]]
    (( current <= peak )) || peak="$current"
    printf 'idle_sample=%s memory_bytes=%s\n' "$sample" "$current" | tee -a "$out/masters-memory.txt"
    sleep 5
  done
  HIVE_MASTERS_BASE_MEMORY_MI="$(((peak + 1048575) / 1048576))"
  export HIVE_MASTERS_BASE_MEMORY_MI
  printf 'idle_base_mib=%s samples=12 interval_seconds=5 agents=0\n' "$HIVE_MASTERS_BASE_MEMORY_MI" | tee -a "$out/masters-memory.txt"
}
