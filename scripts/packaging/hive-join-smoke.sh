#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/../.."
run="hive-proof-$(python3 -c 'import uuid; print(uuid.uuid4().hex[:12])')"
image="$run:local"
tls="$(mktemp -d -p "${RUNNER_TEMP:-${TMPDIR:-/tmp}}")"
cleanup() {
  docker rm -f "$run-redis" "$run-hive" "$run-member" "$run-master" >/dev/null 2>&1 || true
  docker network rm "$run" >/dev/null 2>&1 || true
  docker image rm "$image" >/dev/null 2>&1 || true
  rm -r -- "$tls" || true
}
trap cleanup EXIT
hive=(python -c "import sys; from scripts.hive.cli import main; sys.exit(main(sys.argv[1:]))")

openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj "/CN=$run-hive" -addext "subjectAltName=DNS:$run-hive" \
  -keyout "$tls/key.pem" -out "$tls/cert.pem" 2>/dev/null
chmod 0644 "$tls/cert.pem"
bash scripts/packaging/pull-runtime-image.sh mirror.gcr.io/library/redis:7-alpine
if [[ -n "${SWARM_SMOKE_IMAGE:-}" ]]; then
  docker tag "$SWARM_SMOKE_IMAGE" "$image"
else
  bash scripts/packaging/pull-runtime-image.sh mirror.gcr.io/library/python:3.12.12-slim-bookworm
  docker build --progress=plain -t "$image" .
fi
docker network create "$run" >/dev/null
docker run --pull never -d --name "$run-redis" --network "$run" mirror.gcr.io/library/redis:7-alpine >/dev/null
start_hive() {
  docker run -d --name "$run-hive" --network "$run" --user "$(id -u):$(id -g)" -v "$tls:/tls:ro" \
    -e AGENTIHOOKS_SWARM_REDIS_URL="redis://$run-redis:6379/0" "$@" \
    "$image" "${hive[@]}" serve --host 0.0.0.0 --port 8770 --tls-cert /tls/cert.pem --tls-key /tls/key.pem >/dev/null
  local ready="" logs=""
  for _ in {1..60}; do
    logs="$(docker logs "$run-hive" 2>&1)"
    if [[ $logs == *"hive endpoint on https://"* ]]; then
      ready=1
      break
    fi
    sleep 1
  done
  if [[ -z $ready ]]; then
    printf 'the hive endpoint never started:\n%s\n' "$logs" >&2
    exit 1
  fi
}
start_member() {
  docker run -d --name "$1" --network "$run" -v "$tls/cert.pem:/tls/cert.pem:ro" \
    -e AGENTIHOOKS_DEPLOYMENT=compose -e SSL_CERT_FILE=/tls/cert.pem "$image" sleep infinity >/dev/null
}
save_env() {
  docker exec -i "$1" sh -c 'home="${AGENTIHOOKS_HOME:-$HOME/.agentihooks}"; umask 077; mkdir -p "$home"; cat > "$home/hive.env"'
}
start_hive
start_member "$run-member"

docker exec "$run-member" python -c '
import urllib.error, urllib.request

try:
    urllib.request.urlopen(urllib.request.Request("https://'"$run-hive"':8770/hive/join", data=b"{}"), timeout=5)
except urllib.error.HTTPError as exc:
    assert exc.code == 404, exc.code
    print("hive/join: 404")
else:
    raise SystemExit("/hive/join exists")
'
member_env="$(docker exec "$run-hive" python -c '
import os
from scripts.hive import auth
from scripts.swarm.store import redis_client, redis_url
g = auth.mint(redis_client(), "member", redis_url(os.environ))
print(g["id"])
print(auth.env_text("https://'"$run-hive"':8770", g), end="")
')"
member_id="$(head -n1 <<< "$member_env")"
tail -n +2 <<< "$member_env" | save_env "$run-member"
unset member_env
printf 'member container: minted member %s\n' "$member_id"

docker exec -i "$run-member" python - <<'PY'
import os
import stat
import time
from pathlib import Path
from types import SimpleNamespace

from scripts.hive import daemon, orders, registry
from scripts.inbox.store import InboxStore
from scripts.storage.errors import NotPermitted
from scripts.swarm import idle
from scripts.swarm.keyspace import ROOT
from scripts.swarm.store import redis_client

env_file = Path.home() / ".agentihooks" / "hive.env"
env = dict(line.split("=", 1) for line in env_file.read_text().splitlines())
assert stat.S_IMODE(env_file.stat().st_mode) == 0o600
print("hive.env: mode 0600")
client = redis_client()
member = env["AGENTIHOOKS_HIVE_ID"]
assert client.acl_whoami() == f"hive-{member}"
for command in (
    ("HSET", f"{ROOT}:swarm:proof:config", "max_eng", "99"),
    ("HSET", f"{ROOT}:swarm:proof:tasks", "forged", "{}"),
    ("HSET", f"{ROOT}:hive:other-member", "heartbeat_at", "1"),
    ("HSET", f"{ROOT}:hive:other-member:inbox:item:forged", "state", "done"),
    ("SET", f"{ROOT}:hive:other-member:swarm:proof:wait:other-agent", "{}"),
    ("HSET", f"{ROOT}:inbox:item:forged", "state", "done"),
    ("SET", f"{ROOT}:inbox:owner:master@proof", "forged"),
    ("SET", f"{ROOT}:swarm:proof:heartbeat:other-agent", "{}"),
    ("SET", f"{ROOT}:swarm:proof:stop-blocks:other-agent", "{}"),
    ("INCR", f"{ROOT}:swarm:proof:expert-seq"),
    ("HSET", f"{ROOT}:swarm:proof:expert-missions", "forged", "{}"),
    ("HINCRBY", f"{ROOT}:swarm:proof:expert-launches", "forged", "1"),
    ("SREM", f"{ROOT}:hives", member),
    ("SADD", f"{ROOT}:hives", "forged"),
    ("PEXPIRE", f"{ROOT}:launch-slot:forged", "45000"),
    ("SET", f"{ROOT}:hive-proof", "1"),
    ("FLUSHALL",),
    ("CONFIG", "GET", "maxmemory"),
    ("SET", "outside", "1"),
    ("SET", f"{ROOT}-hive:invite:forged", "1"),
    ("ACL", "LIST"),
):
    try:
        client.execute_command(*command)
    except NotPermitted as refused:
        print(f"{command[0]}: refused ({refused})")
    else:
        raise SystemExit(f"{command[0]} was allowed for a hive member")
client.hset(f"{ROOT}:swarm:proof:executions", "member-granted", "{}")
client.hdel(f"{ROOT}:swarm:proof:executions", "member-granted")
print("HSET swarm executions: allowed for a hive member")
for part in ("expert-lineages", "expert-proofs"):
    client.hset(f"{ROOT}:swarm:proof:{part}", "member-granted", "{}")
    client.hdel(f"{ROOT}:swarm:proof:{part}", "member-granted")
for part in ("expert-running", "expert-closing"):
    client.sadd(f"{ROOT}:swarm:proof:{part}", "member-granted")
    client.srem(f"{ROOT}:swarm:proof:{part}", "member-granted")
print("expert complete keys: allowed for a hive member")
os.environ.update(AGENTIHOOKS_HIVE_ID=member, AGENTIHOOKS_HIVE_REDIS_URL=env["AGENTIHOOKS_HIVE_REDIS_URL"])
assert daemon.hive_id() == member


class NoOrders:
    runtime = SimpleNamespace(herdr=None)

    def __init__(self, redis, hive):
        self.hive = hive
        self.store = SimpleNamespace(redis=redis)
        self.orders = orders.Orders(redis)

    def poll(self):
        return 0

    def poll_commands(self):
        return 0

    def sync_workspaces(self, ttl):
        return None


orders.Consumer.local = classmethod(lambda cls, redis, hive: NoOrders(redis, hive))
daemon.execution_report = lambda redis, local_id, herdr: {"names": [], "panes": {}, "executions": {}}
daemon.beat(client, member)
assert registry.live(registry.show(client, member), int(time.time() * 1000))
assert member in client.smembers(registry.INDEX)
idle.beat(client, "proof", "member-agent", "working", 1)
item = InboxStore(client).send("member-agent", "master@proof", "hello from the member")
assert [mail.id for mail in InboxStore(client).open_items("master@proof")] == [item.id]
assert client.exists(f"{ROOT}:hive:{member}:swarm:proof:heartbeat:member-agent")
assert client.exists(f"{ROOT}:hive:{member}:inbox:item:{item.id}")
assert client.hgetall(f"{ROOT}:swarm:proof:agents") == {}
print(f"Redis as {client.acl_whoami()}: own hive heartbeat, agent heartbeat, inbox send and agent record reads allowed")
PY
docker exec -i -e MEMBER_ID="$member_id" "$run-hive" python - <<'PY'
import os

from scripts.hive import auth
from scripts.inbox import relay
from scripts.inbox.store import InboxStore
from scripts.swarm.store import redis_client

client = redis_client()
member = os.environ["MEMBER_ID"]
assert auth.member(client, member)["name"] == "member"
[sent] = InboxStore(client, world=member).pending_items("master@proof")
assert relay.relay(client) == []
assert InboxStore(client, world=member).get(sent.id).reason == relay.FOREIGN_SENDER
assert InboxStore(client).open_items("master@proof") == []
print("controller relay: a member send whose sender the member does not host is refused")
PY

docker exec -i -e MEMBER_ID="$member_id" "$run-hive" python - <<'PY'
import os
import subprocess

from scripts.hive import auth, hive_state
from scripts.swarm.store import redis_client

client = redis_client()
member = os.environ["MEMBER_ID"]
found = auth.member(client, member)
credentials = hive_state.credentials(client, auth.PREFIX)
assert hive_state.read(credentials, f"ledger.{found['ledger']}") == member
subprocess.run(
    ["python", "-c", "import sys; from scripts.hive.cli import main; sys.exit(main(sys.argv[1:]))", "revoke", member],
    check=True,
)
assert auth.member(client, member) is None
assert auth.members(client) == {}
assert hive_state.read(credentials, f"ledger.{found['ledger']}") is None
assert f"hive-{member}" not in client.acl_users()
print("after revoke: ledger credential and ACL user gone")
PY
docker exec -i "$run-member" python - <<'PY'
from scripts.storage.errors import LoginRefused
from scripts.swarm.store import redis_client

try:
    redis_client()
except LoginRefused as refused:
    print(f"after revoke: Redis refused ({refused})")
else:
    raise SystemExit("the revoked Redis user still connects")
PY
master_env="$(docker exec "$run-hive" python -c '
import os
from scripts.hive import auth
from scripts.swarm.store import RedisStore, SwarmConfig, redis_client, redis_url
client = redis_client()
RedisStore(client).create(SwarmConfig("proof", "/repo", 1, 1, state="running"))
g = auth.mint(client, "master", redis_url(os.environ))
print(g["id"])
print(auth.env_text("https://'"$run-hive"':8770", g), end="")
')"
master_id="$(head -n1 <<< "$master_env")"
docker rm -f "$run-hive" >/dev/null
start_hive -e AGENTIHOOKS_HIVE_MASTER_MEMBERS="$master_id"
start_member "$run-master"
tail -n +2 <<< "$master_env" | save_env "$run-master"
unset master_env
printf 'master container: minted member %s; the restarted hive endpoint lists it as a master\n' "$master_id"
docker exec "$run-master" "${hive[@]}" refresh
docker exec "$run-master" python -c 'import sys; from scripts.swarm.cli import typed; sys.exit(typed(sys.argv[1:]))' \
  proof set effort-min=low effort-max=xhigh
docker exec -i "$run-master" python - <<'PY'
from scripts.hive import auth
from scripts.inbox.seats import SeatRegistry
from scripts.storage.errors import NotPermitted
from scripts.swarm.store import RedisStore, redis_client
from scripts.swarm_v2.masters_channel import MastersChannel

client = redis_client()
assert client.acl_whoami().startswith("hive-")
config = RedisStore(client).config("proof")
assert (config.effort_min, config.effort_max) == ("low", "xhigh"), (config.effort_min, config.effort_max)
print(f"Redis as {client.acl_whoami()}: swarm set effort-min=low effort-max=xhigh landed")
SeatRegistry(client).occupy("master@proof", "proof-master", 1)
posted = MastersChannel(client).post("proof", "proof-master", "master on a hive", 1)
assert posted.number == 1
assert MastersChannel(client).unread("proof", "proof-master") == [posted]
print("masters channel: the listed master member posts and reads")
for command in (
    ("ACL", "LIST"),
    ("SET", "outside", "1"),
    ("SET", f"{auth.PREFIX}:state:credentials:current", "[]"),
):
    try:
        client.execute_command(*command)
    except NotPermitted as refused:
        print(f"{command[0]}: refused for the master member ({refused})")
    else:
        raise SystemExit(f"{command[0]} was allowed for a master member")
PY
printf 'Hive two-container join smoke passed\n'
