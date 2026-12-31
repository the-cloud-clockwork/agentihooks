#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/../.."
source scripts/packaging/owned-label.sh
image="${SWARM_SMOKE_IMAGE:-ghcr.io/the-cloud-clockwork/agentihooks-swarm:dev}"
name="master-reservation-$(python3 -c 'import uuid; print(uuid.uuid4().hex[:12])')"
cleanup() {
  docker rm -f "$name-nats" >/dev/null 2>&1 || true
  docker network rm "$name" >/dev/null 2>&1 || true
}
trap cleanup EXIT
bash scripts/packaging/pull-runtime-image.sh mirror.gcr.io/library/nats:2.15.4-alpine
docker network create "$name" >/dev/null
docker run -d --name "$name-nats" "${owned[@]}" --network "$name" mirror.gcr.io/library/nats:2.15.4-alpine -js >/dev/null
timeout 60 bash -c "until docker logs '$name-nats' 2>&1 | grep -q 'Listening for client connections on'; do sleep 1; done"
docker run --rm -i --network "$name" --entrypoint python \
  -e AGENTIHOOKS_SWARM_STORE=records \
  -e AGENTIHOOKS_BUS=nats \
  -e AGENTIHOOKS_BUS_URL="nats://$name-nats:4222" \
  -e AGENTIHOOKS_SWARM_STORE_CREATE=1 \
  -e AGENTIHOOKS_HOME=/tmp/master-reservation-home \
  -e AGENTIHOOKS_RUNTIME_BACKEND=local \
  "$image" - < tests/swarm/master_reservation_probe.py
printf 'Master login reservation refused the worker, kept the master and latched the closure\n'
