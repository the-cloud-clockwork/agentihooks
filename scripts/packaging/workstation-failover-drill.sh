#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/../.."
: "${SWARM_SMOKE_IMAGE:?the shared smoke image must be built first}"
fixtures=tests/integration/workstation_failover
image="local/workstation-failover:$(python3 -c 'import uuid; print(uuid.uuid4().hex[:12])')"
trap 'docker image rm -f "$image" >/dev/null 2>&1 || true' EXIT
docker build --file "$fixtures/Dockerfile" --build-arg SMOKE_IMAGE="$SWARM_SMOKE_IMAGE" --tag "$image" "$fixtures"
SWARM_SMOKE_IMAGE="$image" python3 -m tests.integration.workstation_failover.drill \
  --output "${FAILOVER_EVIDENCE_DIR:-${RUNNER_TEMP:?}/workstation-failover}"
