#!/usr/bin/env bash
set -euo pipefail

proof="${HERDR_PROOF_DIR:?the isolated proof directory is required}"
root="$(git rev-parse --show-toplevel)"
chart="$root/deploy/helm/agentihooks-swarm"
cluster="herdr-proof-${RANDOM}"
image="hive-herdr-proof:$cluster"
mkdir -p "$proof/build"
export KUBECONFIG="$proof/kubeconfig"
k3d="$proof/k3d-linux-amd64"
cleanup() {
  status=$?
  trap - EXIT || true
  if [[ -s "$KUBECONFIG" ]]; then
    kubectl -n hive-proof get pods -o wide || true
    kubectl -n hive-proof logs deployment/proof-agentihooks-swarm-hive-herdr --tail=80 || true
  fi
  if [[ -x "$k3d" ]]; then
    "$k3d" cluster delete "$cluster" || true
  fi
  exit "$status"
}
trap cleanup EXIT
docker info > /dev/null
for artifact in k3d-linux-amd64 checksums.txt; do
  curl --fail --silent --show-error --location --retry 2 \
    "https://github.com/k3d-io/k3d/releases/download/v5.8.3/$artifact" -o "$proof/$artifact"
done
(cd "$proof" && awk '$2 == "_dist/k3d-linux-amd64" {print $1 "  k3d-linux-amd64"}' checksums.txt | sha256sum -c -)
chmod 0755 "$k3d"
test -f "$root/scripts/swarm_v2/herdr/hive_session.py"
cp -a "$root/scripts" "$root/hooks" "$root/profiles" "$proof/build/"
cat > "$proof/build/Dockerfile" <<'EOF'
FROM ghcr.io/the-cloud-clockwork/agentihooks-hive-worker:dev
COPY scripts /opt/venv/lib/python3.12/site-packages/scripts
COPY hooks /opt/venv/lib/python3.12/site-packages/hooks
COPY profiles /opt/venv/lib/python3.12/site-packages/profiles
EOF
docker build --pull --tag "$image" "$proof/build"
docker image inspect --format 'Proof image {{.Id}}' "$image"
"$k3d" cluster create "$cluster" --image rancher/k3s:v1.32.9-k3s1 --servers 1 --agents 0 \
  --no-lb --kubeconfig-update-default=false --kubeconfig-switch-context=false \
  --k3s-arg '--disable=traefik@server:*' --k3s-arg '--disable=servicelb@server:*' --wait --timeout 120s
"$k3d" kubeconfig get "$cluster" > "$KUBECONFIG"
"$k3d" image import "$image" --cluster "$cluster"
kubectl create namespace hive-proof
for key in operator worker server worker-host; do
  ssh-keygen -q -t ed25519 -N '' -f "$proof/$key"
done
worker=proof-agentihooks-swarm-worker-hive.hive-proof.svc
helper=proof-agentihooks-swarm-hive-herdr.hive-proof.svc
printf '[%s]:2222 %s\n' "$worker" "$(cat "$proof/worker-host.pub")" > "$proof/known_hosts"
printf '[%s]:2222 %s\n' "$helper" "$(cat "$proof/server.pub")" > "$proof/helper_known_hosts"
touch "$proof/credential"
kubectl -n hive-proof create secret generic worker-member --from-file=credential="$proof/credential" \
  --from-file=host_key="$proof/worker-host" --from-file=authorized_keys="$proof/operator.pub"
kubectl -n hive-proof create secret generic herdr-server --from-file=host_key="$proof/server" \
  --from-file=authorized_keys="$proof/operator.pub"
kubectl -n hive-proof create secret generic herdr-client --from-file=worker_key="$proof/worker" \
  --from-file=worker_key.pub="$proof/worker.pub" --from-file=known_hosts="$proof/known_hosts"
kubectl -n hive-proof create secret generic proof-store --from-literal=url=nats://proof-records.hive-proof.svc:4222
kubectl -n hive-proof create secret generic proof-client --from-file=operator="$proof/operator" \
  --from-file=worker="$proof/worker" --from-file=known_hosts="$proof/known_hosts" \
  --from-file=helper_known_hosts="$proof/helper_known_hosts"
cat > "$proof/records.yaml" <<'EOF'
apiVersion: apps/v1
kind: Deployment
metadata:
  name: proof-records
spec:
  replicas: 1
  selector:
    matchLabels: {app: proof-records}
  template:
    metadata:
      labels: {app: proof-records}
    spec:
      containers:
        - name: nats
          image: nats:2.15.4-alpine
          args: ["-js", "-m", "8222"]
          resources:
            requests: {cpu: 20m, memory: 64Mi}
            limits: {memory: 128Mi}
---
apiVersion: v1
kind: Service
metadata:
  name: proof-records
spec:
  selector: {app: proof-records}
  ports:
    - {name: nats, port: 4222}
    - {name: monitor, port: 8222}
EOF
kubectl -n hive-proof apply -f "$proof/records.yaml"
kubectl -n hive-proof rollout status deployment/proof-records --timeout=90s
cat > "$proof/seed.py" <<'PY'
import time
from scripts.hive import registry
from scripts.swarm.store import SwarmConfig, connect

store = connect()
store.create(SwarmConfig('herdr-proof', 'github.com/example/proof', 0, 0))
registry.register(store.redis, 'proof-hive-id', 'hive-p7q9', [])
registry.join(store.redis, 'proof-hive-id', 'proof-worker-0', int(time.time() * 1000),
    started=True, target='ssh://worker@proof-agentihooks-swarm-worker-hive.hive-proof.svc:2222')
PY
kubectl -n hive-proof create configmap proof-seed --from-file="$proof/seed.py"
cat <<EOF | kubectl -n hive-proof apply -f -
apiVersion: batch/v1
kind: Job
metadata:
  name: proof-seed
spec:
  backoffLimit: 0
  template:
    spec:
      restartPolicy: Never
      containers:
        - name: seed
          image: $image
          imagePullPolicy: Never
          command: [/opt/venv/bin/python, /run/proof/seed.py]
          env:
            - {name: AGENTIHOOKS_SWARM_STORE, value: records}
            - {name: AGENTIHOOKS_SWARM_STORE_CREATE, value: "1"}
            - {name: AGENTIHOOKS_BUS, value: nats}
            - name: AGENTIHOOKS_BUS_URL
              valueFrom:
                secretKeyRef: {name: proof-store, key: url}
          volumeMounts:
            - {name: script, mountPath: /run/proof, readOnly: true}
      volumes:
        - {name: script, configMap: {name: proof-seed}}
EOF
kubectl -n hive-proof wait --for=condition=complete job/proof-seed --timeout=60s || {
  kubectl -n hive-proof logs job/proof-seed || true
  exit 1
}
cat > "$proof/sshd_config" <<'EOF'
Port 2222
ListenAddress 0.0.0.0
HostKey /home/worker/host_key
PidFile none
AuthorizedKeysFile /run/herdr-public/authorized_keys
AllowUsers worker
PubkeyAuthentication yes
PasswordAuthentication no
KbdInteractiveAuthentication no
UsePAM no
StrictModes no
DisableForwarding yes
SetEnv HOME=/home/worker PATH=/opt/venv/bin:/usr/local/bin:/usr/bin:/bin
EOF
cat > "$proof/worker.sh" <<'EOF'
#!/usr/bin/env bash
set -euo pipefail
install -m 0600 /run/hive-join/ssh/host_key /home/worker/host_key
exec /usr/sbin/sshd -D -e -f /run/proof-worker/sshd_config
EOF
kubectl -n hive-proof create configmap proof-worker --from-file="$proof/worker.sh" --from-file="$proof/sshd_config"
helm template proof "$chart" --namespace hive-proof -f "$chart/ci/hive-herdr-values.yaml" \
  --set workers.image.repository=hive-herdr-proof --set "workers.image.tag=$cluster" \
  --set workers.image.pullPolicy=Never > "$proof/rendered.yaml"
python - "$proof/rendered.yaml" "$proof/launch.yaml" <<'PY'
import sys
from pathlib import Path
import yaml

objects = [obj for obj in yaml.safe_load_all(Path(sys.argv[1]).read_text()) if obj]
worker = next(obj for obj in objects if obj['kind'] == 'Deployment' and obj['metadata']['name'].endswith('-worker-hive'))
pod = worker['spec']['template']['spec']
container = pod['containers'][0]
container['command'] = ['/usr/bin/tini', '--', '/bin/bash', '/run/proof-worker/worker.sh']
container.pop('lifecycle', None)
container['volumeMounts'].append({'name': 'proof-worker', 'mountPath': '/run/proof-worker', 'readOnly': True})
pod['volumes'].append({'name': 'proof-worker', 'configMap': {'name': 'proof-worker'}})
Path(sys.argv[2]).write_text(yaml.safe_dump_all(objects))
PY
kubectl -n hive-proof apply -f "$proof/launch.yaml"
kubectl -n hive-proof rollout status deployment/proof-agentihooks-swarm-worker-hive --timeout=90s
kubectl -n hive-proof rollout status deployment/proof-agentihooks-swarm-hive-herdr --timeout=90s
cat > "$proof/client.py" <<'PY'
import json
import os
import shutil
import socket
import subprocess
import time
from pathlib import Path

home = Path('/home/worker')
for name in ('operator', 'worker', 'known_hosts', 'helper_known_hosts'):
    shutil.copyfile(Path('/run/client') / name, home / name)
    (home / name).chmod(0o600)
helper = 'proof-agentihooks-swarm-hive-herdr.hive-proof.svc'
worker = 'proof-agentihooks-swarm-worker-hive.hive-proof.svc'

def ssh(host: str, identity: str, hosts: str, command: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(['ssh', '-F', '/dev/null', '-i', str(home / identity), '-p', '2222',
        '-o', 'IdentitiesOnly=yes', '-o', 'BatchMode=yes', '-o', 'StrictHostKeyChecking=yes',
        '-o', f'UserKnownHostsFile={home / hosts}', '-o', 'ConnectTimeout=5', f'worker@{host}', command],
        text=True, capture_output=True, timeout=40, check=False)

command = 'herdr --session default status server --json'
for attempt in range(20):
    ready = ssh(helper, 'operator', 'helper_known_hosts', command)
    reply = json.loads(ready.stdout) if ready.returncode == 0 else {}
    if reply.get('result', reply).get('running') is True:
        break
    time.sleep(2)
assert ready.returncode == 0 and reply.get('result', reply).get('running') is True, ready.stdout + ready.stderr
workspaces = ssh(helper, 'operator', 'helper_known_hosts', 'herdr --session default workspace list')
assert workspaces.returncode == 0 and 'hive-p7q9' in workspaces.stdout, workspaces.stdout + workspaces.stderr
target = f'ssh -F /dev/null -i /home/worker/.ssh/worker_key -p 2222 -o IdentitiesOnly=yes -o BatchMode=yes -o StrictHostKeyChecking=yes -o UserKnownHostsFile=/home/worker/.ssh/known_hosts worker@{worker} true'
routed = ssh(helper, 'operator', 'helper_known_hosts', target)
assert routed.returncode == 0, routed.stderr
assert ssh(worker, 'worker', 'known_hosts', 'true').returncode != 0, 'a different pod reached worker SSH'
allowed = ssh(helper, 'operator', 'helper_known_hosts', "python -c 'import socket; socket.create_connection((\"proof-records\",4222),3).close()'")
assert allowed.returncode == 0, allowed.stderr
blocked = ssh(helper, 'operator', 'helper_known_hosts', "python -c 'import socket; socket.create_connection((\"proof-records\",8222),3).close()'")
assert blocked.returncode != 0, 'herdr egress opened an unapproved store port'
assert socket.create_connection(('proof-records',8222),3), 'the blocked endpoint was not listening'
print('strict SSH into the default herdr session, worker routing and network denials: passed')
PY
kubectl -n hive-proof create configmap proof-client --from-file="$proof/client.py"
client_job() {
  name="$1"
  cat <<EOF | kubectl -n hive-proof apply -f -
apiVersion: batch/v1
kind: Job
metadata:
  name: $name
spec:
  backoffLimit: 0
  template:
    spec:
      restartPolicy: Never
      securityContext: {runAsUser: 10001, runAsGroup: 10001, fsGroup: 10001}
      containers:
        - name: client
          image: $image
          imagePullPolicy: Never
          command: [/opt/venv/bin/python, /run/proof/client.py]
          volumeMounts:
            - {name: home, mountPath: /home/worker}
            - {name: script, mountPath: /run/proof, readOnly: true}
            - {name: keys, mountPath: /run/client, readOnly: true}
      volumes:
        - {name: home, emptyDir: {}}
        - {name: script, configMap: {name: proof-client}}
        - {name: keys, secret: {secretName: proof-client, defaultMode: 288}}
EOF
  kubectl -n hive-proof wait --for=condition=complete "job/$name" --timeout=120s || {
    kubectl -n hive-proof logs "job/$name" || true
    return 1
  }
  kubectl -n hive-proof logs "job/$name"
}
client_job proof-before
kubectl -n hive-proof rollout restart deployment/proof-agentihooks-swarm-hive-herdr
kubectl -n hive-proof rollout status deployment/proof-agentihooks-swarm-hive-herdr --timeout=90s
client_job proof-after
echo 'k3s worker and herdr SSH, stable host identity and network boundaries: passed'
