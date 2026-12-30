#!/usr/bin/env bash
set -euo pipefail

cluster="$(python3 -c 'import uuid; print("worker-hive-" + uuid.uuid4().hex[:12])')"
image=localhost:5001/agentihooks-hive-worker:dev
out="$HOME/scratchpad/worker-hive-proof"
mkdir -p "$out"
cleanup() {
  status=$?
  [[ ${cluster_ready:-false} == true ]] || kill -- ${cluster_pid:+"-$cluster_pid"} ${build_pid:+"-$build_pid"} 2>/dev/null || true
  if [[ "$status" != 0 ]]; then
    kubectl describe pods > "$out/pods.txt" 2>&1 || true
    kubectl logs -l app.kubernetes.io/component=worker-hive --tail=100 > "$out/failed-worker.txt" 2>&1 || true
    kubectl logs -l app.kubernetes.io/component=worker-hive --previous --tail=100 > "$out/previous-worker.txt" 2>&1 || true
    kubectl logs hive-masters --tail=100 > "$out/failed-masters.txt" 2>&1 || true
    kubectl logs deployment/hive-join --tail=100 > "$out/join.txt" 2>&1 || true
    kubectl logs deployment/hive-join --previous --tail=100 > "$out/previous-join.txt" 2>&1 || true
  fi
  if [[ "$status" != 0 && ${cluster_ready:-false} != true ]]; then
    timeout 60 python3 -m scripts.cluster_log < "$out/cluster.log" > "$out/cluster.txt" || echo "the log of the cluster start could not be saved" >&2
    echo "the log of the cluster start:" >&2
    cat "$out/cluster.txt" >&2 || true
    { timeout 20 docker logs "$cluster-control-plane" || true; timeout 40 docker exec "$cluster-control-plane" journalctl --no-pager || true; } 2>&1 \
      | timeout 100 python3 -m scripts.cluster_log > "$out/node.txt" || echo "the log of the cluster node could not be saved" >&2
  fi
  kill ${init_pid:-} ${tools_pid:-} ${browser_pid:-} 2>/dev/null || true
  if [[ ${HIVE_REGISTRY_KEEP:-false} != true ]]; then
    docker rm -f "$cluster-registry" >/dev/null 2>&1 || true
  fi
  kind delete cluster --name "$cluster" || echo "kind could not delete $cluster; the proof keeps exit status $status" >&2
}
trap cleanup EXIT
docker run -d --name "$cluster-registry" -p 127.0.0.1:5001:5000 mirror.gcr.io/library/registry:2 >/dev/null
printf '%s\n' "$cluster-registry" > "$out/registry.txt"
set -m
{
  bash deploy/helm/agentihooks-swarm/ci/create-kind-cluster.sh "$cluster" mirror.gcr.io/kindest/node:v1.37.0 --wait 120s --retain
  docker network connect kind "$cluster-registry"
  docker exec "$cluster-control-plane" mkdir -p /etc/containerd/certs.d/localhost:5001
  printf '[host."http://%s:5000"]\n' "$cluster-registry" | docker exec -i "$cluster-control-plane" cp /dev/stdin /etc/containerd/certs.d/localhost:5001/hosts.toml
  for warm in mirror.gcr.io/library/nats:2.15.4-alpine; do
    docker exec "$cluster-control-plane" crictl pull "$warm" || echo "the node could not pre-pull $warm; the proof loads or pulls it later"
  done
  openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=hive-join -addext subjectAltName=DNS:hive-join \
    -keyout "$out/key.pem" -out "$out/cert.pem" 2>/dev/null
  kubectl create secret generic hive-tls --from-file=key.pem="$out/key.pem" --from-file=cert.pem="$out/cert.pem" >/dev/null
  kubectl apply -f - <<'EOF'
apiVersion: apps/v1
kind: Deployment
metadata:
  name: hive-nats
spec:
  selector:
    matchLabels: {proof: nats}
  template:
    metadata:
      labels: {proof: nats}
    spec:
      containers:
        - name: nats
          image: mirror.gcr.io/library/nats:2.15.4-alpine
          args: [-js]
          readinessProbe:
            tcpSocket: {port: 4222}
            periodSeconds: 1
---
apiVersion: v1
kind: Service
metadata:
  name: hive-nats
spec:
  selector: {proof: nats}
  ports: [{port: 4222}]
EOF
} > "$out/cluster.log" 2>&1 &
cluster_pid=$!
{
build_started="$SECONDS"
if bash deploy/worker/base-current.sh ghcr.io/the-cloud-clockwork/agentihooks-worker:dev "$out/worker-base.ref"; then
  worker_base=published
  worker_image="$(cat "$out/worker-base.ref")"
else
  worker_base=rebuilt
  worker_image=localhost:5001/worker-base:dev
  docker buildx build -f docker/swarm-node/Dockerfile --output "type=image,name=$worker_image,push=true,unpack=false" .
fi
docker buildx build -f deploy/worker/Dockerfile --build-arg WORKER_IMAGE="$worker_image" --build-arg AGENTIHOOKS_REF="${AGENTIHOOKS_REF:-dev}" \
  --build-arg AGENTIHOOKS_SOURCE=local --build-arg AGENTIHOOKS_VERSION="${AGENTIHOOKS_VERSION:-0.0.0}" --output "type=image,name=$image,push=true,unpack=false" .
docker buildx imagetools inspect "$image" > "$out/image.txt"
printf 'worker_hive_image_build_seconds=%s\nworker_base=%s\n' "$((SECONDS - build_started))" "$worker_base" | tee "$out/build.txt"
} &
build_pid=$!
set +m
wait -n "$cluster_pid" "$build_pid"
wait "$build_pid"
wait "$cluster_pid"
cluster_ready=true
grep "did not start, deleting it" "$out/cluster.log" || true
if [[ ${HIVE_CYCLE:-false} == true ]]; then
  bash deploy/worker/kind-cycle.sh "$out"
  exit
fi
in_pod() {
  kubectl run "$1" --image="$image" --restart=Never --attach --rm --quiet --pod-running-timeout=120s --overrides="$(python3 -c '
import json, sys
name, image, script, home = sys.argv[1:]
container = {"name": name, "image": image, "command": ["bash", "-c", script]}
spec = {"containers": [container]}
if home:
    container["volumeMounts"] = [{"name": "home", "mountPath": "/home/worker"}]
    spec["volumes"] = [{"name": "home", "emptyDir": {"medium": "Memory"}}]
    spec["securityContext"] = {"fsGroup": 10001}
print(json.dumps({"spec": spec}))
' "$1" "$image" "$2" "${3:-}")" > "$out/$1.txt"
}
in_pod init 'agentihooks init --profile engineer && grep -qx "<!-- profile: engineer -->" "$HOME/.claude/CLAUDE.md"' tmpfs &
init_pid=$!
in_pod tools 'claude --version && codex --version && herdr --version && git --version && vim --version && bash /usr/local/bin/wt.sh root && node --version && npm --version && uv --version && gh --version && test "$(gws --version | head -1)" = "gws 0.22.5" && test "$(stat -c "%a %u" /usr/local/libexec/gws)" = "711 0" && ruff --version && test "$(getent passwd worker | cut -d: -f7)" = /bin/bash && test "$(npm config get prefix)" = "$HOME/.local" && [[ ":$PATH:" == *":$HOME/.local/bin:"* ]] && test "$(command -v agentihooks)" = /opt/venv/bin/agentihooks && agentihooks hive --help && cd /opt/venv/lib/python3.12/site-packages && ls -d agentihooks-*.dist-info >&2 && test "$(echo agentihooks-*.dist-info)" = "agentihooks-'"${AGENTIHOOKS_VERSION:-0.0.0}"'.dist-info"' &
tools_pid=$!
in_pod browser 'cd "$(mktemp -d)" && npm install --no-save --no-audit --no-fund playwright@1.65.0 >/dev/null && npx playwright install --only-shell chromium >/dev/null && node -e "const {chromium} = require(\"playwright\"); (async () => { const browser = await chromium.launch(); const page = await browser.newPage({viewport: {width: 1920, height: 1080}}); await page.goto(\"about:blank\"); const size = await page.evaluate(() => [innerWidth, innerHeight].join(\" by \")); await browser.close(); if (size !== \"1920 by 1080\") throw new Error(size); console.log(\"headless browser loaded about:blank at \" + size); })().catch((error) => { console.error(error); process.exit(1); });"' &
browser_pid=$!
kubectl apply -f - <<EOF
apiVersion: apps/v1
kind: Deployment
metadata:
  name: hive-join
spec:
  selector:
    matchLabels: {proof: join}
  template:
    metadata:
      labels: {proof: join}
    spec:
      securityContext: {runAsUser: 10001, runAsGroup: 10001, fsGroup: 10001}
      containers:
        - name: join
          image: $image
          imagePullPolicy: IfNotPresent
          command: [agentihooks, hive, serve, --host, 0.0.0.0, --port, "8770", --tls-cert, /tls/cert.pem, --tls-key, /tls/key.pem]
          readinessProbe:
            tcpSocket: {port: 8770}
            periodSeconds: 1
          env:
            - {name: AGENTIHOOKS_SWARM_STORE, value: records}
            - {name: AGENTIHOOKS_SWARM_STORE_CREATE, value: "1"}
            - {name: AGENTIHOOKS_BUS, value: nats}
            - {name: AGENTIHOOKS_BUS_URL, value: "nats://hive-nats:4222"}
          volumeMounts:
            - {name: tls, mountPath: /tls, readOnly: true}
      volumes:
        - name: tls
          secret: {secretName: hive-tls}
---
apiVersion: v1
kind: Service
metadata:
  name: hive-join
spec:
  selector: {proof: join}
  ports: [{port: 8770}]
EOF
kubectl rollout status deployment/hive-nats --timeout=120s
kubectl rollout status deployment/hive-join --timeout=120s
mint_member() {
  local member_env
  member_env="$(kubectl exec deployment/hive-join -- python -c '
import sys
from scripts.hive import auth
from scripts.swarm.store import redis_client
print(auth.env_text("https://hive-join:8770", auth.mint(redis_client(), sys.argv[1])), end="")
print("AGENTIHOOKS_BUS=nats\nAGENTIHOOKS_BUS_URL=nats://hive-nats:4222")
' "$1")"
  printf '%s' "$member_env" | kubectl create secret generic "$2" --from-file=credential=/dev/stdin >/dev/null
}
mint_member worker hive-member
mint_member masters hive-masters-member
[[ "$(kubectl exec deployment/hive-join -- stat -c %a /home/worker)" == 755 ]]
login="$(mktemp -d)"
ssh-keygen -q -t ed25519 -N '' -C 'kind masters login' -f "$login/key"
kubectl create secret generic hive-masters-ssh --from-file=key="$login/key" --from-file=authorized_keys="$login/key.pub" >/dev/null
wait "$init_pid"
wait "$tools_pid"
wait "$browser_pid"
sha256sum -c deploy/helm/agentihooks-swarm-deps.sha256
helm template proof deploy/helm/agentihooks-swarm --show-only templates/worker-hive.yaml \
  --set hiveOnly=true \
  --set workers.replicas=1 --set workers.maxAgents=1 --set workers.drainSeconds=120 --set workers.image.repository=localhost:5001/agentihooks-hive-worker \
  --set workers.image.pullPolicy=IfNotPresent --set workers.credentialSecret.name=hive-member --set workers.credentialSecret.key=credential \
  --set workers.caSecret.name=hive-tls --set workers.caSecret.key=cert.pem | kubectl apply -f -
kubectl apply -f - <<EOF
apiVersion: v1
kind: Pod
metadata:
  name: hive-masters
spec:
  restartPolicy: Never
  securityContext: {runAsUser: 10002, runAsGroup: 10002, fsGroup: 10002}
  containers:
    - name: masters
      image: $image
      imagePullPolicy: IfNotPresent
      env:
        - {name: HIVE_RUNS, value: masters}
        - {name: HIVE_MAX_AGENTS, value: "1"}
        - {name: HIVE_CREDENTIAL_FILE, value: /run/hive-join/credential}
        - {name: HIVE_SSH_AUTHORIZED_KEYS_FILE, value: /run/hive-ssh/authorized_keys}
        - {name: SSL_CERT_FILE, value: /run/hive-ca/cert.pem}
        - {name: SWARM_HIVE_ID, value: hive-masters}
      volumeMounts:
        - {name: join, mountPath: /run/hive-join, readOnly: true}
        - {name: ssh, mountPath: /run/hive-ssh, readOnly: true}
        - {name: ca, mountPath: /run/hive-ca, readOnly: true}
        - {name: worker-home, mountPath: /home/worker}
    - name: worker
      image: $image
      imagePullPolicy: IfNotPresent
      command: [sleep, infinity]
      securityContext: {runAsUser: 10001, runAsGroup: 10001}
  volumes:
    - name: join
      secret: {secretName: hive-masters-member}
    - name: ssh
      secret: {secretName: hive-masters-ssh}
    - name: ca
      secret: {secretName: hive-tls, items: [{key: cert.pem, path: cert.pem}]}
    - name: worker-home
      emptyDir: {}
EOF
deployment=proof-agentihooks-swarm-worker-hive
kubectl rollout status "deployment/$deployment" --timeout=120s
prove_worker() {
kubectl exec -i deployment/hive-join -- env HIVE="$1" EXCLUDED="${2:-master}" python - <<'PY'
import json, os, time
from scripts.hive import registry
from scripts.hive.orders import CommandOrder, Orders
from scripts.swarm.store import redis_client

redis, hive = redis_client(), os.environ['HIVE']
excluded = os.environ['EXCLUDED'].split(',')
orders = Orders(redis)
order = CommandOrder('scratch-reap', 'reap', name='scratch-absent')
orders.command(hive, order)
record = None
for _ in range(60):
    record = registry.show(redis, hive)
    if record and registry.live(record, int(time.time() * 1000)) and record['excluded'] == excluded:
        break
    time.sleep(1)
assert record and registry.live(record, int(time.time() * 1000)), 'pod did not register a live hive'
assert record['ui'] == 'no' and record['ephemeral'] == 'yes'
assert record['excluded'] == excluded and record['max_agents'] == 1 and 'roles' not in record
print('pod registered a live worker hive with its excluded list and capacity')
ack = None
for _ in range(60):
    ack = orders.command(hive, order)
    if ack:
        break
    time.sleep(1)
assert ack and ack.status == 'done', f'scratch order not acknowledged: {ack}'
assert redis.xlen(orders.commands(hive)) == 0
print(json.dumps({'scratch_order': order.action, 'ack': ack.status, 'pending': 0}, sort_keys=True))
PY
}
member_id() {
  local member
  for _ in {1..60}; do
    member="$(kubectl exec "$1" -- python3 -c 'import hooks.config; from scripts.hive.scope import member; print(member())')"
    if [[ -n "$member" ]]; then
      printf '%s\n' "$member"
      return
    fi
    sleep 1
  done
  echo 'pod did not acquire hive membership' >&2
  return 1
}
pod="$(kubectl get pods -l app.kubernetes.io/component=worker-hive -o jsonpath='{.items[0].metadata.name}')"
member="$(member_id "$pod")"
prove_worker "$member" | tee "$out/orders.txt"
masters_member="$(member_id hive-masters)"
[[ "$masters_member" != "$member" ]]
prove_worker "$masters_member" ci,dispatch,eng,expert,plan,review | tee "$out/masters.txt"
masters_home() {
kubectl exec -i hive-masters -- bash -euxo pipefail -s <<'SCRIPT'
  test "$(id -u):$(id -g):$HOME" = 10002:10002:/home/master
  test "$(stat -c '%U %a' "$HOME/.agentihooks/hive.env")" = 'master 600'
  python3 -c 'import os; from scripts import herdr_host; herdr_host.ensure_server(dict(os.environ))' < /dev/null
  test "$(stat -c %U "$HOME/.config/herdr/herdr.sock")" = master
  test "$(ssh -n -p 2222 -i /run/hive-ssh/key -o BatchMode=yes -o StrictHostKeyChecking=no -o UserKnownHostsFile=/dev/null \
    master@127.0.0.1 'echo "$HOME $NPM_CONFIG_PREFIX $AGENTIHOOKS_HOME"' | tail -n 1)" = '/home/master /home/master/.local /home/master/.agentihooks'
  test ! -r /usr/local/libexec/gws
  test -z "$(ls -A /home/worker)"
SCRIPT
}
masters_home
echo 'the image started as user 10002 joined with its own credential, runs its herdr and sshd from /home/master and wrote nothing under /home/worker' | tee -a "$out/masters.txt"
masters_use_their_servers() {
kubectl exec -i "$1" -c masters -- bash -ec 'mkdir -p /tmp/.github/ci-tools; cat > /tmp/.github/ci-tools/serena.lock' < .github/ci-tools/serena.lock
kubectl exec -i "$1" -c masters -- bash -euo pipefail -s <<'SCRIPT'
  export PATH="$HOME/.local/bin:$PATH"
  env -u SSL_CERT_FILE uv tool install --quiet --constraints /tmp/.github/ci-tools/serena.lock serena-agent==1.7.0
  agentihooks mcp start < /dev/null
  env -u SSL_CERT_FILE agentihooks serena start < /dev/null
  git init --quiet "$HOME/dev/own"
  printf 'def own() -> None: ...\n' > "$HOME/dev/own/own.py"
  git -C "$HOME/dev/own" add own.py
  git -C "$HOME/dev/own" commit --quiet --message own
  python3 - <<'PY'
import asyncio, json, os, re
from pathlib import Path

import hooks.config
from scripts import install, mcp_client

install._merge_mcp_to_user_scope({'serena': {'type': 'http', 'url': 'http://127.0.0.1:8643/mcp'}})
servers = json.loads((Path.home() / '.claude.json').read_text())['mcpServers']
assert os.environ['AGENTIHOOKS_LOCAL_SECRET'] not in json.dumps(servers), 'an entry holds the secret itself'


async def use(name, tool, arguments):
    entry = servers[name]
    filled = lambda found: os.environ.get(found[1], found[2] or '')
    sent = {key: re.sub(r'\$\{(\w+)(?::-([^}]*))?\}', filled, value) for key, value in entry['headers'].items()}
    async with mcp_client.connect({'mcpServers': {name: {**entry, 'headers': sent}}}, timeout=120) as client:
        reply = await client.call_tool_mcp(tool, arguments)
    assert not reply.is_error, mcp_client.texts(reply)
    print(f"{name} at {entry['url']} answered {tool} through the entry of the masters home")


asyncio.run(use('agentihooks', 'connector_status', {}))
asyncio.run(use('serena', 'activate_project', {'project': str(Path.home() / 'dev/own')}))
PY
  set -a
  . "$HOME/.agentihooks/local-servers.env"
  set +a
  claude mcp list < /dev/null > /tmp/mcp-list
  cat /tmp/mcp-list
  test "$(grep -cE '^(agentihooks|serena): .*Connected$' /tmp/mcp-list)" = 2
  setsid python3 -P -m scripts.hive.master_google session -- sleep 600 < /dev/null > /tmp/holder 2>&1 &
SCRIPT
}
worker_is_refused() {
kubectl exec -i "$1" -c "$2" -- env LOGIN_PORT="$3" SERVER_PORTS="$4" python3 - <<'PY'
import os, subprocess, sys, time, urllib.error, urllib.request
from pathlib import Path


def rows(table):
    path = Path(table)
    return [line.split() for line in path.read_text().splitlines()[1:]] if path.exists() else []


def code(url, body):
    try:
        with urllib.request.urlopen(urllib.request.Request(url, data=body), timeout=10) as answer:
            return answer.status
    except urllib.error.HTTPError as refusal:
        return refusal.code


assert os.getuid() == 10001
tables = {'/proc/net/tcp': '127.0.0.1', '/proc/net/tcp6': '[::1]'}
listening = {
    (host, int(row[1].rpartition(':')[2], 16)) for table, host in tables.items() for row in rows(table)
    if row[3] == '0A' and row[7] == '10002'
}
logins, servers = ({int(port) for port in os.environ[name].split()} for name in ('LOGIN_PORT', 'SERVER_PORTS'))
assert logins | servers <= {port for _, port in listening}, listening
for host, port in sorted(listening):
    if port in logins:
        login = ['ssh', '-n', '-p', str(port), '-o', 'BatchMode=yes', '-o', 'StrictHostKeyChecking=no']
        login += ['-o', 'UserKnownHostsFile=/dev/null', 'master@' + host.strip('[]'), 'true']
        done = subprocess.run(login, capture_output=True, text=True, timeout=60)
        assert done.returncode == 255 and 'Permission denied' in done.stderr, done
    else:
        calls = {'/mcp': b'{}', '/': None, '/status.json': None, '/release': b'{}', '/agentihooks/state': None}
        answers = {path: code(f'http://{host}:{port}{path}', body) for path, body in calls.items()}
        assert set(answers.values()) == {403}, (host, port, answers)
    print(f'port {port} of the masters container refused the worker at {host}')
found = []
for _ in range(30):
    found = [row[-1] for row in rows('/proc/net/unix') if row[-1].startswith('@agentihooks-master-google-')]
    if found:
        break
    time.sleep(1)
[holder] = found
ask = [sys.executable, '-P', '-m', 'scripts.hive.master_google', 'gws', '--', '--version']
env = {**os.environ, 'AGENTIHOOKS_MASTER_GOOGLE_SOCKET': holder[1:]}
done = subprocess.run(ask, env=env, capture_output=True, text=True, timeout=60)
assert "this process is not part of the master's session" in done.stderr, done
print('the Google sign in holder of the masters container refused the worker')
PY
}
masters_use_their_servers hive-masters
worker_is_refused hive-masters worker 2222 '8644 8645'
echo 'a worker beside the masters container got no answer from its servers, and the masters home used both through its own entries' | tee -a "$out/masters.txt"
a_dead_server_leaves_no_port() {
kubectl exec -i "$1" -c masters -- python3 - <<'PY'
import os, signal
from scripts import mcp_daemon

pid = mcp_daemon.served_pid()
assert pid, 'no server of the masters home runs'
os.kill(pid, signal.SIGKILL)
PY
kubectl exec -i "$1" -c "$2" -- python3 - <<'PY'
import errno, itertools, os, socket, time

assert os.getuid() == 10001
for _ in range(50):
    try:
        socket.create_connection(('127.0.0.1', 8644), 1).close()
    except ConnectionRefusedError:
        break
    time.sleep(0.1)
else:
    raise SystemExit('the killed server still answers')
addresses = [(socket.AF_INET, '127.0.0.1'), (socket.AF_INET, '0.0.0.0'), (socket.AF_INET6, '::1'), (socket.AF_INET6, '::')]
options = [(), (socket.SO_REUSEADDR,), (socket.SO_REUSEPORT,), (socket.SO_REUSEADDR, socket.SO_REUSEPORT)]
for (family, address), port, chosen in itertools.product(addresses, (8644, 8645), options):
    with socket.socket(family) as own:
        for option in chosen:
            own.setsockopt(socket.SOL_SOCKET, option, 1)
        try:
            own.bind((address, port))
        except OSError as refused:
            absent = address == '::1' and refused.errno == errno.EADDRNOTAVAIL
            assert absent or refused.errno == errno.EADDRINUSE, refused
        else:
            raise SystemExit(f'the worker took port {port} at {address} with {chosen}')
print('the worker could take neither port of the masters container while its server was dead')
PY
kubectl exec "$1" -c masters -- agentihooks mcp start < /dev/null
}
a_dead_server_leaves_no_port hive-masters worker
echo 'a worker could not take the port of a masters server that was killed, and the server came back on it' | tee -a "$out/masters.txt"
kubectl apply -f - <<EOF
apiVersion: v1
kind: Pod
metadata:
  name: hive-masters-late
spec:
  restartPolicy: Never
  securityContext: {runAsUser: 10002, runAsGroup: 10002, fsGroup: 10002}
  initContainers:
    - name: worker
      image: $image
      imagePullPolicy: IfNotPresent
      restartPolicy: Always
      securityContext: {runAsUser: 10001, runAsGroup: 10001}
      startupProbe:
        exec: {command: [test, -e, /tmp/taken]}
        periodSeconds: 1
        failureThreshold: 60
      command:
        - python3
        - -uc
        - |
          import pathlib, socket
          with socket.create_server(('127.0.0.1', 8644)) as taken:
              print('took port 8644')
              pathlib.Path('/tmp/taken').touch()
              while True:
                  client, _ = taken.accept()
                  with client:
                      if sent := client.recv(65536):
                          print('heard', sent)
  containers:
    - name: masters
      image: $image
      imagePullPolicy: IfNotPresent
      env:
        - {name: HIVE_RUNS, value: masters}
EOF
masters_stop_at_a_taken_port() {
  local code=
  for _ in {1..120}; do
    code="$(kubectl get pod "$1" -o jsonpath='{.status.containerStatuses[?(@.name=="masters")].state.terminated.exitCode}')"
    [[ -z "$code" ]] || break
    sleep 1
  done
  kubectl logs "$1" -c masters | tee "$out/masters-late.txt"
  [[ "$code" == 1 ]]
  grep -qx 'worker-hive: port 8644 is held by user 10001 outside this container' "$out/masters-late.txt"
}
masters_stop_at_a_taken_port hive-masters-late
[[ "$(kubectl logs hive-masters-late -c worker)" == 'took port 8644' ]]
echo 'a masters container beside a worker that took its port first stopped, named the port and sent nothing to it' | tee -a "$out/masters.txt"
kubectl logs "$pod" > "$out/worker.log"
restarts="$(kubectl get pod "$pod" -o jsonpath='{.status.containerStatuses[0].restartCount}')"
[[ "$restarts" == 0 ]]
hold_agent() {
kubectl exec -i deployment/hive-join -- env HIVE="$member" STEP="$1" NAME="${2:-}" python - <<'PY'
import os
from scripts.swarm.store import PREFIX, AgentRecord, RedisStore, redis_client

store = RedisStore(redis_client())
if os.environ['STEP'] == 'start':
    store.redis.sadd(f'{PREFIX}:index', 'drain-proof')
    store.names.adopt('drain-proof', '999999', '', '')
    name = store.names.next('drain-proof', 'eng')
    store.start_execution('drain-proof', AgentRecord(name, 'eng', 't1', seat='eng-1@drain-proof', hive=os.environ['HIVE']))
    print(name)
elif os.environ['STEP'] == 'draining':
    import time
    from scripts.hive import registry
    for _ in range(30):
        if registry.show(store.redis, os.environ['HIVE']).get('draining') == 'yes':
            break
        time.sleep(1)
    else:
        raise AssertionError('the preStop did not mark the hive draining')
else:
    store.drop_agent('drain-proof', os.environ['NAME'])
    store.redis.srem(f'{PREFIX}:index', 'drain-proof')
PY
}
held="$(hold_agent start)"
started="$(kubectl get pod "$pod" -o jsonpath='{.status.containerStatuses[0].state.running.startedAt}')"
[[ -n "$started" ]]
kubectl patch deployment "$deployment" --type merge -p '{"spec":{"strategy":{"type":"Recreate","rollingUpdate":null}}}'
kubectl rollout restart "deployment/$deployment"
hold_agent draining
for _ in {1..5}; do
  sleep 1
  [[ "$(kubectl get pod "$pod" -o jsonpath='{.status.containerStatuses[0].state.running.startedAt}')" == "$started" ]] || { echo "the hive drain preStop let $pod stop while an agent worked" >&2; exit 1; }
  [[ "$(kubectl get pods -l app.kubernetes.io/component=worker-hive -o name)" == "pod/$pod" ]] || { echo "a replacement hive pod started while $pod drained" >&2; exit 1; }
done
echo "the hive drain preStop marked $pod draining and kept it running while its agent worked, with no replacement pod" | tee "$out/drain.txt"
hold_agent finish "$held"
kubectl wait --for=delete "pod/$pod" --timeout=25s
hook_failures="$(kubectl get events --field-selector "involvedObject.name=$pod,reason=FailedPreStopHook" -o name)"
if [[ -n "$hook_failures" ]]; then
  echo "the hive drain preStop failed on $pod" >&2
  exit 1
fi
echo "the hive drain preStop released $pod within 25 seconds of its agent finishing" | tee -a "$out/drain.txt"
kubectl rollout status "deployment/$deployment" --timeout=120s
replacement="$(kubectl get pods -l app.kubernetes.io/component=worker-hive -o jsonpath='{.items[0].metadata.name}')"
[[ "$replacement" != "$pod" ]]
replacement_member="$(member_id "$replacement")"
[[ "$replacement_member" == "$member" ]]
prove_worker "$replacement_member" | tee "$out/replacement.txt"
echo 'replacement pod reused the mounted member credential without minting again' | tee -a "$out/replacement.txt"
echo 'worker hive kind registration and scratch order acknowledgement: passed'
source deploy/worker/masters-proof.sh
kubectl delete pod hive-masters --wait=true
kubectl create secret generic hive-masters-tls --from-file=cert.pem="$out/cert.pem" >/dev/null
node="$(kubectl get nodes -o jsonpath='{.items[0].metadata.name}')"
masters_manifest="$out/masters.yaml"
helm template proof deploy/helm/agentihooks-swarm --show-only templates/worker-hive.yaml \
  --set hiveOnly=true --set workers.replicas=1 --set workers.maxAgents=1 --set workers.drainSeconds=60 \
  --set workers.image.repository=localhost:5001/agentihooks-hive-worker --set workers.image.pullPolicy=IfNotPresent \
  --set workers.credentialSecret.name=hive-member --set workers.credentialSecret.key=credential \
  --set workers.caSecret.name=hive-tls --set workers.caSecret.key=cert.pem \
  --set "workers.node=$node" --set hiveStorage.image=mirror.gcr.io/library/alpine:3.20 \
  --set hiveStorage.default.homes=/var/lib/two-pods/homes --set hiveStorage.default.tmp=/var/lib/two-pods/tmp \
  "${masters_values[@]}" > "$masters_manifest"
python3 -c 'import sys,yaml; print(yaml.safe_dump_all(d for d in yaml.safe_load_all(open(sys.argv[1])) if d and d["kind"] == "Job"))' "$masters_manifest" | kubectl apply -f -
kubectl wait --for=condition=complete job/proof-agentihooks-swarm-storage --timeout=90s
python3 -c 'import sys,yaml; print(yaml.safe_dump_all(d for d in yaml.safe_load_all(open(sys.argv[1])) if d and d["kind"] != "Job"))' "$masters_manifest" | kubectl apply -f -
kubectl rollout status "deployment/$deployment" --timeout=240s
masters_pod="$(kubectl get pods -l app.kubernetes.io/component=worker-hive -o jsonpath='{.items[0].metadata.name}')"
prove_container_homes "$masters_pod" "$image" "$out"
measure_masters_base "$masters_pod" "$out"
masters_use_their_servers "$masters_pod"
worker_is_refused "$masters_pod" worker-hive '' '8644 8645'
kubectl exec "$masters_pod" -c masters -- python3 -m scripts.hive.rollout ready
kubectl exec "$masters_pod" -c masters -- python3 -c '
from pathlib import Path
from tempfile import TemporaryDirectory
with TemporaryDirectory() as staging:
    marker = Path(staging) / "unready"
    marker.symlink_to("/tmp", target_is_directory=True)
    marker.replace("/tmp/hive-ready")
'
if kubectl exec "$masters_pod" -c masters -- python3 -m scripts.hive.rollout ready; then
  echo 'masters readiness did not use its own temporary marker' >&2
  exit 1
fi
kubectl exec "$masters_pod" -c worker-hive -- python3 -m scripts.hive.rollout ready
kubectl exec "$masters_pod" -c masters -- python3 -c 'from pathlib import Path; marker = Path("/tmp/hive-ready"); marker.unlink(); marker.touch()'
kubectl exec "$masters_pod" -c masters -- agentihooks hive drain --wait 0
worker_member="$(kubectl exec "$masters_pod" -c worker-hive -- python3 -c 'import hooks.config; from scripts.hive.scope import member; print(member())')"
master_member="$(kubectl exec "$masters_pod" -c masters -- python3 -c 'import hooks.config; from scripts.hive.scope import member; print(member())')"
[[ "$worker_member" != "$master_member" ]]
kubectl exec deployment/hive-join -- env WORKER_MEMBER="$worker_member" MASTER_MEMBER="$master_member" python3 -c '
import os
from scripts.hive import registry
from scripts.swarm.store import redis_client
client = redis_client()
assert registry.show(client, os.environ["MASTER_MEMBER"])["draining"] == "yes"
assert registry.show(client, os.environ["WORKER_MEMBER"]).get("draining", "no") == "no"
'
kubectl rollout restart "deployment/$deployment"
kubectl rollout status "deployment/$deployment" --timeout=240s
echo 'single hive pod: both container identities, private homes, idle masters memory and independent drain passed' | tee "$out/masters.txt"
if [[ ${HIVE_TWO_PODS:-false} == true ]]; then
  bash deploy/worker/kind-two-pods.sh "$image" "$out"
fi
