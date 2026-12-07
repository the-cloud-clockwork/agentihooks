#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/../.."
image="${SWARM_SMOKE_IMAGE:-ghcr.io/the-cloud-clockwork/agentihooks-swarm:dev}"
name="master-reservation-$(python3 -c 'import uuid; print(uuid.uuid4().hex[:12])')"
cleanup() {
  docker rm -f "$name-redis" >/dev/null 2>&1 || true
  docker network rm "$name" >/dev/null 2>&1 || true
}
trap cleanup EXIT
bash scripts/packaging/pull-runtime-image.sh mirror.gcr.io/library/redis:7
docker network create "$name" >/dev/null
docker run -d --name "$name-redis" --network "$name" mirror.gcr.io/library/redis:7 >/dev/null
timeout 60 bash -c "until docker exec '$name-redis' redis-cli ping 2>/dev/null | grep -q PONG; do sleep 1; done"
docker run --rm -i --network "$name" --entrypoint python \
  -e AGENTIHOOKS_SWARM_REDIS_URL="redis://$name-redis:6379/0" \
  -e AGENTIHOOKS_HOME=/tmp/master-reservation-home \
  -e AGENTIHOOKS_RUNTIME_BACKEND=local \
  "$image" - < scripts/packaging/master_reservation_probe.py
printf 'Master login reservation refused the worker, kept the master and latched the closure\n'
