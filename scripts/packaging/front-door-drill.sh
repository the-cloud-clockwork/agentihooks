#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/../.."
source scripts/packaging/owned-label.sh
: "${SWARM_SMOKE_IMAGE:?the shared smoke image must be built first}"
nats_image="mirror.gcr.io/library/nats:2.15.4-alpine"
output="${FRONT_DOOR_DRILL_DIR:-${RUNNER_TEMP:?}/front-door-drill}"
name="front-door-drill-$(python3 -c 'import uuid; print(uuid.uuid4().hex[:12])')"
trap 'docker rm -f "$name" "$name-nats" >/dev/null 2>&1 || true' EXIT
mkdir -p "$output/bin"
bash scripts/packaging/pull-runtime-image.sh "$nats_image"
docker create --name "$name-nats" "${owned[@]}" "$nats_image" >/dev/null
docker cp "$name-nats:/usr/local/bin/nats-server" "$output/bin/nats-server"
docker run --name "$name" "${owned[@]}" --network none --user "$(id -u):$(id -g)" --tmpfs /tmp:exec \
  -v "$PWD:/drill:ro" -v "$output:/out" -e HOME=/tmp -e PYTHONDONTWRITEBYTECODE=1 \
  -e PYTHONPATH=/drill:/drill/tests/integration \
  --entrypoint sh "$SWARM_SMOKE_IMAGE" -c \
  'PATH="/out/bin:$PATH" exec python -m front_door_drill.drill --output /out/records "$@"' drill "$@"
