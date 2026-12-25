#!/usr/bin/env bash
set -euo pipefail

work="$1"
cli="$2"
here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
export AGENTIHOOKS_HOME="$work/old-home"
stack="$AGENTIHOOKS_HOME/swarm-stack"
mkdir -p "$stack"
cp -a "$here/old-stack/." "$stack/"
mkdir -p "$stack/deploy/compose/tls"
password="$(python3 -c 'import secrets; print("swarm-" + secrets.token_urlsafe())')"
printf '%s\n' SWARM_DEPLOYMENT=compose SWARM_BIND=127.0.0.1 SWARM_HIVE_ID=compose-controller SWARM_IMAGE_TAG=release \
  "SWARM_REDIS_PASSWORD=$password" SWARM_PORT=28765 SWARM_REDIS_PORT=26379 > "$stack/.env"
bash "$here/pull-runtime-image.sh" mirror.gcr.io/library/redis:7
cd "$stack"
project=agentihooks-swarm
docker compose --project-name "$project" up --detach --no-build --wait --wait-timeout 300 2>&1 | tail -5
python="$(dirname "$cli")/python"
create="$("$python" -c 'from scripts.swarm.swarm_init import CREATE; print(CREATE)')"
"$python" -c '
import json
from scripts.swarm import swarm_init
content = swarm_init.seed(swarm_init.parser().parse_args(["older-swarm"]))
print(json.dumps({"name": "older-swarm", "content": content, "repo": "/tmp", "flags": []}))
' | docker compose --project-name "$project" exec -T -e LEDGER_HOST=127.0.0.1 swarm python -c "$create"
docker compose --project-name "$project" exec -T swarm python -c '
from scripts.swarm.store import connect
print("older stack, swarms on Redis:", connect().slugs())
'
before="$(sha256sum .env compose.yaml)"
if "$cli" swarm init smoke-swarm --operator-asked "run the older stack proof" > "$work/refused.log" 2>&1; then
  echo 'swarm init took the older stack' >&2
  exit 1
fi
cat "$work/refused.log"
grep -q 'this stack keeps its keys in Redis' "$work/refused.log"
[[ "$before" == "$(sha256sum .env compose.yaml)" ]]
docker compose --project-name "$project" ps --services | grep -qx redis
echo 'the refusal left the older stack as it was'

docker compose --project-name "$project" stop front controller api swarm 2>&1 | tail -1
move() { docker compose --project-name "$project" run --rm --no-deps -T controller python -m scripts.inbox.records_move "$@"; }
move provision --replicas 1
move to-nats --apply
move count | tee "$work/count.log"
grep -q '"the keys are in": "records"' "$work/count.log"

docker compose --project-name "$project" down 2>&1 | tail -1
sed -i '/^SWARM_REDIS_/d' .env
if ! "$cli" swarm init smoke-swarm --operator-asked "run the older stack proof"; then
  docker logs --tail 60 "$project-controller-1" 2>&1
  exit 1
fi
after=(docker compose --project-name "$project" --file compose.yaml --file deploy/compose/host.yaml)
"${after[@]}" exec -T swarm python -c '
from scripts.swarm.store import connect
found = connect().slugs()
assert "older-swarm" in found, found
print("after the move, swarms on NATS:", sorted(found))
'
if "${after[@]}" ps --all --services | grep -i redis; then
  echo 'the stack still runs a Redis' >&2
  exit 1
fi
echo 'older stack move proof passed: guide steps, no Redis left, the older swarm is still there'
