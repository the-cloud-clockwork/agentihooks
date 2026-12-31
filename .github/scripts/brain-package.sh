#!/usr/bin/env bash
set -euo pipefail

python="$1"
lock="scripts/packaging/brain.lock"
wanted="$(cut -d ' ' -f 3 "$lock")"
installed="$("$python" -c '
import json
from importlib.metadata import PackageNotFoundError, distribution

try:
    print(json.loads(distribution("agentibrain").read_text("direct_url.json") or "{}").get("url", ""))
except PackageNotFoundError:
    pass
')"
if [[ "$installed" == "$wanted" ]]; then
  echo "The brain package of the lock is installed"
  exit 0
fi
unset UV_CONSTRAINT
bash .github/scripts/pypi-retry.sh "Install the brain package" -- uv pip install --python "$python" --no-deps --require-hashes -r "$lock"
