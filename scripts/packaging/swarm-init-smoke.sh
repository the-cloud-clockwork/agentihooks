#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/../.."
owned=label=com.docker.compose.project=agentihooks-swarm
if [[ -n "$(docker ps --all --quiet --filter "$owned")$(docker volume ls --quiet --filter "$owned")" ]]; then
  printf 'A stack named agentihooks-swarm already runs on this host; the smoke would replace and remove it.\n' >&2
  exit 1
fi
work="$(mktemp -d -p "${RUNNER_TEMP:-${TMPDIR:-/tmp}}")"
export AGENTIHOOKS_HOME="$work/agentihooks-home" NO_COLOR=1
trap 'docker compose --project-name agentihooks-swarm down --volumes >/dev/null 2>&1 || true' EXIT
bash scripts/packaging/pull-runtime-image.sh mirror.gcr.io/library/nats:2.15.1-alpine
if [[ -n "${SWARM_SMOKE_IMAGE:-}" ]]; then
  docker tag "$SWARM_SMOKE_IMAGE" ghcr.io/the-cloud-clockwork/agentihooks-swarm:release
else
  bash scripts/packaging/pull-runtime-image.sh ghcr.io/the-cloud-clockwork/agentihooks-swarm:release
fi
start=$SECONDS
uv venv --python "${SWARM_INIT_PYTHON:-python3}" "$work/venv"
SETUPTOOLS_SCM_PRETEND_VERSION=0.0.0 uv pip install --quiet --python "$work/venv/bin/python" .
printf 'Swarm init smoke package installation: %ss\n' "$((SECONDS - start))"
cd "$work"
for run in first second; do
  start=$SECONDS
  "$work/venv/bin/agentihooks" swarm init smoke-swarm --operator-asked "run the swarm init smoke" | tee "$work/$run.log"
  printf 'Swarm init smoke %s init: %ss\n' "$run" "$((SECONDS - start))"
  grep -qx 'Swarm stack ready: nats, swarm, api and controller are healthy.' "$work/$run.log"
done
first="$(sed -n 's/^  1\. Open the ledger: //p' "$work/first.log")"
second="$(sed -n 's/^  1\. Open the ledger: //p' "$work/second.log")"
[[ -n "$first" && "$first" == "$second" ]]
python3 - "$first" <<'PY'
import sys
import urllib.request

with urllib.request.urlopen(sys.argv[1], timeout=5) as response:
    body = response.read()
assert response.status == 200 and b"<title>HOME</title>" in body
print(f"GET {sys.argv[1]}: 200, ledger home HTML ({len(body)} bytes)")
PY
python3 - "$AGENTIHOOKS_HOME/swarm-stack/.env" <<'PY'
import json
import socket
import sys
from pathlib import Path

rows = (line.partition("=") for line in Path(sys.argv[1]).read_text().splitlines())
stack = {name: value for name, _, value in rows}


def answer(login: dict[str, str]) -> str:
    with socket.create_connection(("127.0.0.1", int(stack["SWARM_NATS_PORT"])), timeout=5) as server:
        lines = server.makefile("rb")
        lines.readline()
        server.sendall(f"CONNECT {json.dumps({'verbose': False, **login})}\r\nPING\r\n".encode())
        return lines.readline().decode().strip()


refused, taken = answer({}), answer({"user": "swarm", "pass": stack["SWARM_NATS_PASSWORD"]})
assert "Authorization Violation" in refused and taken == "PONG", (refused, taken)
print(f"the published NATS port: without the login {refused}, with it {taken}")
PY
printf 'Swarm init smoke passed from the installed package: two runs, one ledger address\n'
docker compose --project-name agentihooks-swarm down --volumes >/dev/null 2>&1
bash "$OLDPWD/scripts/packaging/old-stack-move-proof.sh" "$work" "$work/venv/bin/agentihooks"
