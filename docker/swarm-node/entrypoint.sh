#!/usr/bin/env bash
set -euo pipefail

{ /opt/swarm-node/ssh/start.sh || echo "terminal endpoint did not start; task execution continues" >&2; } &

supervise_mcp() {
    local child=""
    trap 'if [[ -n "$child" ]]; then kill "$child" 2>/dev/null || true; wait "$child" 2>/dev/null || true; fi; exit 0' TERM INT
    while true; do
        python -m hooks.mcp >&2 &
        child="$!"
        wait "$child" || true
        sleep 1 &
        child="$!"
        wait "$child" || true
        child=""
    done
}

if [[ "${1:-}" == python && "${2:-}" == /opt/swarm-node/supervisor.py ]]; then
    agentihooks herdr apply >&2
    agentihooks herdr check >&2
    supervise_mcp &
    mcp="$!"
    "$@" &
    worker="$!"
    trap 'kill "$worker" "$mcp" 2>/dev/null || true; wait "$worker" 2>/dev/null || true; wait "$mcp" 2>/dev/null || true; exit 143' TERM INT
    status=0
    wait "$worker" || status="$?"
    kill "$mcp" 2>/dev/null || true
    wait "$mcp" 2>/dev/null || true
    exit "$status"
fi
exec /usr/bin/tini -- "$@"
