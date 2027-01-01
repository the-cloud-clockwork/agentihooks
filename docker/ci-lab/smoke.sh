#!/usr/bin/env bash
# Offline smoke of a CI lab worker image: the entrypoint self test, no sudo, bwrap, semgrep, helm, the pinned gh, the baked lockfile digest,
# the script that picks what only a base needs, the venv imports, the packages' bytecode and a trampoline of one file
# from the image's own working directory, an install of the CI tools' packages without network, then a start of the
# worker as the lab chart runs it, on a full work root that belongs to another user, up to its first lease call.
set -euo pipefail

image="${1:?usage: smoke.sh IMAGE LOCK_DIGEST}"
digest="${2:?usage: smoke.sh IMAGE LOCK_DIGEST}"

docker run --rm --network none "$image" --self-test

docker run --rm -i --network none -e LOCK_DIGEST="$digest" --entrypoint bash "$image" -s <<'CHECKS'
set -euo pipefail
if command -v sudo; then
  echo "sudo is still installed" >&2
  exit 1
fi
if [[ -e /etc/sudoers || -e /etc/sudoers.d ]]; then
  echo "a sudoers file is still present" >&2
  exit 1
fi
bwrap --version
/usr/bin/tini --version
unit=(env "HOME=$(mktemp -d)" SEMGREP_ENABLE_VERSION_CHECK=0 PATH=/opt/agentihooks-venv/bin:/usr/local/bin:/bin:/usr/bin)
"${unit[@]}" semgrep --version
"${unit[@]}" helm version
if [[ "$(cat /opt/agentihooks-venv/lockfile.sha256)" != "$LOCK_DIGEST" ]]; then
  echo "the baked lockfile digest is not the digest of the lock this image was built from" >&2
  exit 1
fi
locks="$(mktemp -d)"
printf 'gone==1.0\nkept==1.0\n' > "$locks/base"
printf 'kept==1.0\n' > "$locks/head"
bash /opt/ci-lab/base-only-deps.sh "$locks/base" "$locks/head" echo | grep -x -- '--no-deps gone==1.0'
"${unit[@]}" gh version | grep -F "gh version 2.103.3 "
/opt/agentihooks-venv/bin/python -m scripts.ci_lab_smoke pytest xdist nats yaml boto3
brain_cache="$(mktemp -d)"
brain_env="$(mktemp -d)"
cp -a /opt/ci-lab/brain-cache/. "$brain_cache/"
uv venv --python /opt/agentihooks-venv/bin/python "$brain_env"
brain_tree="$(mktemp -d)"
mkdir -p "$brain_tree/scripts/packaging"
cp "$brain_cache/brain.lock" "$brain_tree/scripts/packaging/brain.lock"
cd "$brain_tree"
uv pip install --python "$brain_env/bin/python" --offline --cache-dir "$brain_cache" \
  --no-deps --require-hashes -r scripts/packaging/brain.lock
cd "$OLDPWD"
brain_version="$(/opt/agentihooks-venv/bin/python -c 'from importlib.metadata import version; print(version("agentibrain"))')"
"$brain_env/bin/python" -c 'import json, sys; from importlib.metadata import distribution; package = distribution("agentibrain"); assert package.version == sys.argv[1]; assert json.loads(package.read_text("direct_url.json"))["url"] == sys.argv[2]; print(f"offline brain version: {package.version}")' \
  "$brain_version" "$(awk '{print $3}' "$brain_cache/brain.lock")"
/opt/agentihooks-venv/bin/python -c 'import sys; from importlib.util import find_spec; from pathlib import Path; bare = [name for name in sys.argv[1:] if not Path(find_spec(name).cached).is_file()]; sys.exit(f"without bytecode: {bare}" if bare else 0)' fastmcp mcp pydantic starlette uvicorn agentibrain
tree="$(mktemp -d)"
mkdir "$tree/scripts"
printf 'def fee(amount, rate):\n    return amount * rate + 1\n' > "$tree/scripts/sample.py"
/opt/agentihooks-venv/bin/python -c 'import sys; from pathlib import Path; from scripts.ci_lab import run_mutation; names = run_mutation.trampoline(Path(sys.argv[1]), "scripts/sample.py", {2}); assert len(names) > 1, names' "$tree"
tools="$(mktemp -d)"
"${unit[@]}" python -m venv "$tools"
cd /opt/ci-lab
"${unit[@]}" "$tools/bin/python" -m pip install --quiet --constraint .github/ci-tools/parser.lock --constraint .github/ci-tools/lint-tools.lock --constraint .github/ci-tools/browser-crypto.lock PyYAML==6.0.3 jsonschema==4.25.1 orjson==3.13.0 packaging==26.3 lz4==4.4.5 cryptography==50.0.2 tree-sitter==0.26.0 tree-sitter-bash==0.25.1
CHECKS

docker run --rm -i --network none --user 1001:1001 --read-only --cap-drop ALL --security-opt no-new-privileges \
  --memory 8g --tmpfs /work:mode=0777 --tmpfs /tmp:mode=1777 \
  -e CI_LAB_SCHEDULER_URL=http://127.0.0.1:9 -e CI_LAB_SLOTS=1 -e CI_LAB_GIT_MIRROR=/cache/git/agentihooks.git \
  -e UV_CACHE_DIR=/cache/uv -e CI_LAB_WORK_ROOT=/work \
  -e CI_LAB_FLAKES=/work/flakes.jsonl -e CI_LAB_MUTATION_CACHE=/work/mutation-cache -e CI_LAB_KILLERS=/work/killers \
  -e CI_LAB_MUTATION_BUDGET=1800 -e CI_LAB_MUTATION_CAP=1 --entrypoint bash "$image" -s <<'START'
set -euo pipefail
root="$CI_LAB_WORK_ROOT"
log="$(mktemp)"
mkdir -p "$root/trees/head/sealed" "$root/locked"
touch "$root/trees/head/sealed/file" "$root/manifest.json"
chmod 555 "$root/trees/head/sealed" "$root/trees/head"
chmod 000 "$root/locked"
agentihooks ci-lab-worker 2> "$log" &
worker=$!
trap 'kill -KILL "$worker" 2>/dev/null || true' EXIT
polls="${SMOKE_POLLS:-240}"
leased=""
for _ in $(seq "$polls"); do
  if ! kill -0 "$worker" 2>/dev/null; then
    cat "$log" >&2
    echo "the worker exited before its first lease call on a work root that belongs to another user" >&2
    exit 1
  fi
  if grep -q "lease call failed" "$log"; then
    leased=yes
    break
  fi
  sleep 0.5
done
left="$(ls -A "$root" | tr '\n' ' ')"
if [[ -z "$leased" || "$left" != "runs venvs " ]]; then
  cat "$log" >&2
  echo "the worker made no lease call or left its work root holding: $left" >&2
  exit 1
fi
kill -TERM "$worker"
for _ in $(seq "$polls"); do
  if ! kill -0 "$worker" 2>/dev/null; then
    wait "$worker"
    exit 0
  fi
  sleep 0.5
done
echo "the worker did not exit after SIGTERM" >&2
exit 1
START
