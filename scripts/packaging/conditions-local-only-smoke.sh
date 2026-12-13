#!/usr/bin/env bash
set -euo pipefail

repo="$(cd "$(dirname "$0")/../.." && pwd)"
python="${SMOKE_PYTHON:-python3}"
work="$(mktemp -d -p "${RUNNER_TEMP:-${TMPDIR:-/tmp}}")"
trap 'rm -rf -- "$work" || true' EXIT
export AGENTIHOOKS_HOME="$work/agentihooks-home" NO_COLOR=1 PYTHONPATH="$repo"
unset AGENTIHOOKS_HIVE_ID AGENTIHOOKS_HIVE_URL SWARM_HIVE_ID AGENTIHOOKS_BUNDLE_PATH
mkdir -p "$AGENTIHOOKS_HOME/conditions"
cd "$work"

check() {
  "$python" -m scripts.install conditions --local-only > "$work/out.log"
}

condition="$AGENTIHOOKS_HOME/conditions/pre-bash-smoke.sh"
printf '#!/usr/bin/env bash\nexit 0\n' > "$condition"
chmod +x "$condition"
if check; then
  printf 'A runtime store condition passed the local only check.\n' >&2
  exit 1
fi
grep -q "runtime store.*$condition" "$work/out.log"
printf 'Conditions local only smoke: a runtime store condition is listed and the check exits 1.\n'

rm -- "$condition"
check
grep -q '^No local only conditions' "$work/out.log"
printf 'Conditions local only smoke: with no runtime condition the check exits 0.\n'
