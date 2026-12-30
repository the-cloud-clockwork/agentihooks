#!/usr/bin/env bash
set -euo pipefail

out="$1"
registry=localhost:5001
hub=agentihooks-swarm
slug=cycle
node=worker-001
agents=8
make="agentihooks hive create --node $node --max-agents $agents"
cycle=deploy/worker/cycle
bus="nats://$hub-nats.$hub.svc:4222"
marks="$out/cycle-marks.txt"
standin_pid=
: > "$marks"
mark() { printf '%s %s\n' "$(date -u +%FT%TZ)" "$*" | tee -a "$marks"; }
bao() { kubectl -n "$hub" exec -i deployment/openbao -- bao "$@"; }
workstation() { kubectl -n workstation exec -i workstation -- bash -o pipefail -c '. "$HOME/cycle.sh"; '"$1"; }
hive_evidence() {
  local name pod
  name="$(sed -n 's/.* hive create \(hive-[a-z0-9]*\): invite: .*/\1/p' "$out/cycle-create.txt" | head -n 1)"
  [[ -n "$name" ]] || return 0
  pod="$(kubectl -n "$name" get pods -l app.kubernetes.io/component=worker-hive -o jsonpath='{.items[0].metadata.name}')"
  kubectl -n "$name" logs "$pod" -c worker-hive --tail=200 > "$out/cycle-hive.txt" 2>&1 || true
  kubectl -n "$name" exec "$pod" -c worker-hive -- cat /home/worker/cycle-engineer.log > "$out/cycle-engineer.txt" 2>&1 || true
}
finish() {
  local status=$?
  [[ -z "$standin_pid" ]] || kill "$standin_pid" 2>/dev/null || true
  if [[ "$status" != 0 ]]; then
    kubectl get pods -A -o wide > "$out/cycle-pods.txt" 2>&1 || true
    kubectl get events -A --sort-by=.lastTimestamp 2>&1 | tail -80 > "$out/cycle-events.txt" || true
    for part in controller hub hive-join; do
      kubectl -n "$hub" logs "deployment/$hub-$part" --all-containers --tail=150 > "$out/cycle-$part.txt" 2>&1 || true
    done
    kubectl -n "$hub" logs "$hub-ledger-0" --tail=100 > "$out/cycle-ledger.txt" 2>&1 || true
    kubectl -n "$hub" logs "$hub-nats-0" -c nats --tail=60 > "$out/cycle-nats.txt" 2>&1 || true
    [[ ! -f "$out/cycle-create.txt" ]] || hive_evidence || true
    tail -n 40 "$out"/cycle-*.txt >&2 || true
  fi
  exit "$status"
}
trap finish EXIT

mark "building the hub image and the two stand in images"
docker buildx build --build-arg "VERSION=${AGENTIHOOKS_VERSION:-0.0.0}" --output "type=image,name=$registry/agentihooks-swarm:dev,push=true,unpack=false" . &
hub_build=$!
for target in hive workstation; do
  tag="$target"
  [[ "$target" != hive ]] || tag=cycle
  docker buildx build -f "$cycle/Dockerfile" --target "$target" --build-arg "HIVE_IMAGE=$registry/agentihooks-hive-worker:dev" \
    --output "type=image,name=$registry/agentihooks-hive-worker:$tag,push=true,unpack=false" "$cycle"
done
kubectl create namespace "$hub"
kubectl create namespace workstation
until kubectl -n workstation get serviceaccount default >/dev/null 2>&1; do sleep 1; done
kubectl label node --all "cycle.agentihooks.io/node=$node"
kubectl apply -f "$cycle/crd.yaml"
kubectl wait --for=condition=Established crd/externalsecrets.external-secrets.io --timeout=60s
kubectl apply -f "$cycle/hub.yaml"
kubectl -n "$hub" rollout status deployment/openbao --timeout=180s
kubectl -n "$hub" rollout status deployment/postgres --timeout=180s
kubectl -n workstation wait --for=condition=Ready pod/workstation --timeout=300s

tls="$(mktemp -d)"
names="DNS:localhost,IP:127.0.0.1"
for service in "$hub-ledger" "$hub-hive-join"; do
  names+=",DNS:$service,DNS:$service.$hub,DNS:$service.$hub.svc,DNS:$service.$hub.svc.cluster.local"
done
openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj /CN=cycle -addext "subjectAltName=$names" \
  -keyout "$tls/tls.key" -out "$tls/tls.crt" 2>/dev/null
kubectl -n "$hub" create secret generic cycle-tls --from-file="$tls/tls.key" --from-file="$tls/tls.crt" --from-file=ca.crt="$tls/tls.crt"
kubectl -n workstation exec -i workstation -- bash -c 'cat - /etc/ssl/certs/ca-certificates.crt > "$HOME/ca.pem"' < "$tls/tls.crt"
kubectl -n workstation exec -i workstation -- bash -c 'mkdir -p "$HOME/.local/bin" && cat > "$HOME/.local/bin/kubectl" && chmod 0755 "$HOME/.local/bin/kubectl"' < "$(command -v kubectl)"
kubectl -n workstation exec -i workstation -- env BUS="$bus" HUB="$hub" python3 - > "$tls/trust.json" <<'PY'
import json, os

from scripts import openbao_kv
from scripts.hive import nats_trust

bao = openbao_kv.OpenBao(f"http://openbao.{os.environ['HUB']}.svc:8200", "cycle")
keys = nats_trust._keys(bao, os.environ["BUS"])
openbao_kv.merge(bao, nats_trust.SIGNER_PATH, {"member_swarms": {}})
login = nats_trust.service_creds(keys["account"], {"user": "cycle-hub"})
print(json.dumps({"nats": nats_trust.trust_values(keys, {}), "login": login, "operator": keys["operator"].public}))
PY
part() { python3 -c 'import json, sys; print(json.load(open(sys.argv[1]))[sys.argv[2]])' "$tls/trust.json" "$1"; }
python3 -c 'import json, sys; print(json.dumps({"nats": json.load(open(sys.argv[1]))["nats"]}))' "$tls/trust.json" > "$tls/trust.yaml"
part login > "$tls/nats.creds"
kubectl -n "$hub" create secret generic cycle-bus --from-file="$tls/nats.creds"
python3 -u "$cycle/cluster.py" > "$out/cycle-standins.txt" 2>&1 &
standin_pid=$!
for _ in {1..60}; do
  ! kubectl -n "$hub" get secret "$hub-nats-signer" >/dev/null 2>&1 || break
  sleep 1
done
wait "$hub_build"
helm install "$hub" deploy/helm/agentihooks-swarm -n "$hub" -f "$cycle/hub-values.yaml" -f "$tls/trust.yaml" \
  --set "hive.join.natsSigner.trustedOperator=$(part operator)" --set "hub.bus.url=$bus"
kubectl -n "$hub" rollout status "statefulset/$hub-nats" --timeout=180s
kubectl -n "$hub" rollout status "statefulset/$hub-ledger" --timeout=240s
kubectl -n "$hub" exec -i "$hub-ledger-0" -- env AGENTIHOOKS_DEPLOYMENT=local AGENTIHOOKS_SWARM_STORE_CREATE=1 SLUG="$slug" python - <<'PY'
import os

from scripts.swarm.store import SwarmConfig, connect
from scripts.swarm_ledger.new_ledger import create
from scripts.swarm_ledger.repository import postgres

slug = os.environ["SLUG"]
postgres.PostgresLedgerRepository(postgres.url(os.environ)).migrate()
task = {
    "title": "Show that the new hive runs an engineer",
    "phase": "p1",
    "lane": "eng",
    "kind": "ops",
    "description": "The engineer of this scratch swarm joins from the new hive, works, and hands off when the hive drains. "
    "Done when the hive list names the engineer on the new hive.",
}
create(slug, {"title": "Hive cycle", "phases": [{"title": "Run one engineer"}], "tasks": [task]}, "swarm")
lanes = {"eng": {"agent": "claude", "profile": "engineer"}}
connect().create(
    SwarmConfig(slug, "/home/worker/dev/scratch", 1, 0, scaling="manual", max_agents=0, lanes=lanes)
)
print(f"scratch swarm {slug} registered with one open engineer task")
PY
for deployment in controller hub hive-join; do
  kubectl -n "$hub" rollout restart "deployment/$hub-$deployment"
done
for deployment in controller hub hive-join; do
  kubectl -n "$hub" rollout status "deployment/$hub-$deployment" --timeout=240s
done

join_env() { kubectl -n "$hub" get deployment "$hub-hive-join" -o jsonpath="{.spec.template.spec.containers[0].env[?(@.name==\"$1\")].value}"; }
store="$(join_env AGENTIHOOKS_SWARM_STORE)"
kubectl -n workstation exec -i workstation -- bash -c 'umask 077; cat > "$HOME/bus.creds"' < "$tls/nats.creds"
kubectl -n workstation exec -i workstation -- bash -c 'cat > "$HOME/cycle.sh"' <<EOF
export PATH="\$HOME/.local/bin:\$PATH" SWARM_HIVE_ID=workstation SSL_CERT_FILE="\$HOME/ca.pem"
export OPENBAO_URL=http://openbao.$hub.svc:8200 OPENBAO_TOKEN=cycle
export AGENTIHOOKS_BUS=nats AGENTIHOOKS_BUS_URL=$bus AGENTIHOOKS_BUS_CREDENTIALS="\$HOME/bus.creds"
export AGENTIHOOKS_NATS_SIGNER=agentihooks/hub/nats-signer AGENTIHOOKS_NATS_TRUSTED_OPERATOR=$(part operator)
export AGENTIHOOKS_HOSTED_LEDGER_URL=https://$hub-ledger.$hub.svc:8765 AGENTIHOOKS_SWARM_URL=https://$hub-ledger.$hub.svc:8765
EOF
kubectl -n workstation exec -i workstation -- bash -c 'mkdir -p "$HOME/.agentihooks" "$HOME/.ssh"; cat > "$HOME/.agentihooks/cycle.env"; ssh-keygen -q -t ed25519 -N "" -C cycle -f "$HOME/.ssh/id_ed25519"' <<EOF
AGENTIHOOKS_SWARM_STORE=${store:-records}
AGENTIHOOKS_STATE_BUS_BUCKETS=$(join_env AGENTIHOOKS_STATE_BUS_BUCKETS)
AGENTIHOOKS_HOSTED_LEDGER_URL=https://$hub-ledger.$hub.svc:8765
AGENTIHOOKS_SWARM_DATABASE_URL=postgresql://postgres@postgres.$hub.svc:5432/ledger
AGENTIHOOKS_SERENA=false
AGENTIHOOKS_PROFILE=engineer
EOF
printf 'AGENTIHOOKS_HIVE_URL=https://%s-hive-join.%s.svc:8770\nAGENTIHOOKS_BUS=nats\nAGENTIHOOKS_BUS_URL=%s\n' "$hub" "$hub" "$bus" > "$tls/like"
python3 - "$tls" "$hub" <<'PY' | bao kv put -mount=secret k8s/agentihooks-swarm-workstation-hive - >/dev/null
import json, sys
from pathlib import Path

folder, hub = Path(sys.argv[1]), sys.argv[2]
record = {"credential": (folder / "like").read_text(), "swarm_url": f"https://{hub}-ledger.{hub}.svc:8765"}
print(json.dumps({**record, "ca_pem": (folder / "tls.crt").read_text()}))
PY
bao kv put -mount=secret agentihooks/claude-creds AH_CC_TOKEN_cycle=stand-in >/dev/null
workstation 'python3 -c "import os; from scripts import herdr_host; herdr_host.ensure_server(dict(os.environ))" < /dev/null'
workstation 'agentihooks hive set workstation ui=yes'

if kubectl get namespaces -o name | grep '^namespace/hive-'; then
  echo 'a hive exists before the cycle' >&2
  exit 1
fi
workstation "$make --dry-run" > "$out/cycle-dry-run.txt" 2>&1 || { cat "$out/cycle-dry-run.txt" >&2; exit 1; }
mark "command: $make"
workstation "$make" 2>&1 | tee "$out/cycle-create.txt"
mark "ended: $make"
name="$(sed -n 's/.* hive create \(hive-[a-z0-9]*\): engineer: .*/\1/p' "$out/cycle-create.txt")"
engineer="$(sed -n 's/.*: engineer: \(engineer@[^ ]*\) in .*/\1/p' "$out/cycle-create.txt")"
[[ -n "$name" && -n "$engineer" ]]
workstation 'agentihooks hive list' | tee "$out/cycle-list.txt"
grep -q "name=$name.*live" "$out/cycle-list.txt"
joined=
for _ in {1..60}; do
  workstation 'agentihooks hive list' > "$out/cycle-list.txt"
  ! grep -qE "$engineer[[:space:]]+(complete|partial)" "$out/cycle-list.txt" || { joined=yes; break; }
  sleep 2
done
[[ -n "$joined" ]] || { echo "$engineer did not pass its launch checks on $name" >&2; exit 1; }
hive_evidence
mark "seen: $engineer, an engineer of the scratch swarm $slug, joined and runs on $name"
[[ "$(kubectl -n "$name" get pods -l app.kubernetes.io/component=worker-hive -o jsonpath='{.items[*].spec.containers[?(@.name=="worker-hive")].env[?(@.name=="HIVE_MAX_AGENTS")].value}')" == "$agents" ]]
held() {
  kubectl get namespaces -o name | grep '^namespace/hive-'
  for record in "agentihooks-hive-$name" agentihooks-swarm-workstation-hive-settings; do
    bao kv get -mount=secret -format=json "k8s/$record" | python3 -c 'import json, sys; print(json.load(sys.stdin)["data"]["metadata"]["version"])'
  done
  workstation 'herdr machine list --json | python3 -c "import json, sys; print(sorted((one[\"label\"], one[\"target\"]) for one in json.load(sys.stdin)))"
    cat "$HOME/gitops/state.json" "$HOME/.agentihooks/hive-create.json"
    agentihooks hive list | sed -nE "s/^([0-9a-z]+)[[:space:]]+name=([^[:space:]]+).*/\1 \2/p"'
}
held > "$out/cycle-held-before.txt"
workstation "$make" 2>&1 | tee "$out/cycle-again.txt"
held > "$out/cycle-held-after.txt"
grep -q "hive create $name: already made on $node for $agents agents; checking it" "$out/cycle-again.txt"
diff "$out/cycle-held-before.txt" "$out/cycle-held-after.txt"
mark "again: the same command ran a second time and changed nothing"
mark "command: agentihooks hive remove $name"
workstation "agentihooks hive remove $name" 2>&1 | tee "$out/cycle-remove.txt"
mark "ended: agentihooks hive remove $name"
grep -qx "hive remove $name: every step ended" "$out/cycle-remove.txt"
grep -q '; 1 handed off: ' "$out/cycle-remove.txt"
for _ in {1..120}; do
  [[ -n "$(kubectl get namespace "$name" --ignore-not-found -o name)" ]] || break
  sleep 1
done
[[ -z "$(kubectl get namespace "$name" --ignore-not-found -o name)" ]]
mark "gone: the namespace and the pod of $name"
workstation 'agentihooks hive list' > "$out/cycle-list-after.txt"
workstation 'herdr machine list --json' > "$out/cycle-machines-after.txt"
if grep "$name" "$out/cycle-list-after.txt" "$out/cycle-machines-after.txt"; then
  echo "$name is still listed after its removal" >&2
  exit 1
fi
if bao kv get -mount=secret "k8s/agentihooks-hive-$name" >/dev/null 2>&1; then
  echo "OpenBao still holds the record of $name" >&2
  exit 1
fi
mark "gone: $name from the hive list, herdr and OpenBao"
python3 "$cycle/times.py" "$marks" "$out/cycle-create.txt" "$out/cycle-remove.txt" | tee "$out/cycle.txt"

mark "creating a replacement throwaway hive for the drained engineer successor"
workstation "$make" 2>&1 | tee "$out/cycle-successor-create.txt"
successor="$(sed -n 's/.*: engineer: \(engineer@[^ ]*\) in .*/\1/p' "$out/cycle-successor-create.txt")"
[[ -n "$successor" && "$successor" != "$engineer" ]]
workstation "export CYCLE_PREDECESSOR=$engineer CYCLE_SUCCESSOR=$successor; python3 -" <<'PY' | tee "$out/cycle-transfer.txt"
import os
import time

from scripts.handoff import transfers
from scripts.swarm.store import connect

store = connect()
predecessor, successor = (os.environ[key] for key in ("CYCLE_PREDECESSOR", "CYCLE_SUCCESSOR"))
deadline = time.monotonic() + 180
while time.monotonic() < deadline:
    row = next((row for row in transfers.list_transfers(store, "cycle") if row["predecessor"] == predecessor), None)
    if row and row["successor"] == successor and row["continuity"]["state"] == "confirmed":
        assert row["continuity"]["by"] == successor
        assert row["handoff"] and row["next"] in row["handoff"]
        print(f"successor {successor} read transfer {row['id']} from drained engineer {predecessor}")
        print(row["handoff"])
        break
    time.sleep(2)
else:
    raise SystemExit("the drained engineer successor did not confirm reading its handoff")
PY
mark "seen: the successor read and confirmed the drained engineer document"
