#!/usr/bin/env bash
# Live smoke test of the claude ai slots: real sessions on a stored login, in a throwaway home.
#
# Usage: scripts/claude_slot_smoke.sh [--code CHECKOUT]
set -euo pipefail

root="$(cd "$(dirname "$0")/.." && pwd)"
py="$(command -v python3)"
for found in "${AGENTIHOOKS_PYTHON:-}" "$root/.venv/bin/python" "$root/../.venv/bin/python"; do
  if [[ -x "$found" ]] && "$found" -c "import hooks" 2>/dev/null; then
    py="$found"
    break
  fi
done
cd "$root"
exec "$py" -m scripts.claude_slot_smoke "$@"
