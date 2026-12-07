#!/usr/bin/env bash
set -euo pipefail

# ruleid: feature-herdr-worker-entrypoint
agentihooks herdr apply >&2
if [[ "${1:-}" == python && "${2:-}" == /opt/swarm-node/supervisor.py ]]; then
    # ok: feature-herdr-worker-entrypoint
    agentihooks herdr apply >&2
    # ok: feature-herdr-worker-entrypoint
    agentihooks herdr check >&2
    # ruleid: feature-herdr-worker-entrypoint
    agentihooks herdr check
    # ruleid: feature-herdr-worker-entrypoint
    agentihooks herdr configure >&2
    exec "$@"
fi
