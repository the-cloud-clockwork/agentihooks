#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/../.."
: "${SWARM_SMOKE_IMAGE:?the shared smoke image must be built first}"
python3 -m scripts.packaging.failover_drill --output "${FAILOVER_EVIDENCE_DIR:-${RUNNER_TEMP:?}/workstation-failover}"
