#!/usr/bin/env bash
set -euo pipefail

if [[ ! "${HIVE_RUNS:=workers}" =~ ^(workers|masters)$ ]]; then
  echo "worker-hive: HIVE_RUNS is workers or masters, not '$HIVE_RUNS'" >&2
  exit 1
fi
export NPM_CONFIG_PREFIX="$HOME/.local" PATH="${PATH//\/home\/worker\/.local\/bin/$HOME/.local/bin}"
read -ra master_services <<< "${HIVE_MASTER_SERVICES-}"
masterless=
if [[ -n "${KUBERNETES_SERVICE_HOST:-}" ]]; then
  export AGENTIHOOKS_HIVE_CLUSTER_POD=true
  (( ${#master_services[@]} )) || masterless=yes
fi
if [[ -n "$masterless" && -n "${OPENBAO_URL+set}${OPENBAO_TOKEN+set}" ]]; then
  exec env -u OPENBAO_URL -u OPENBAO_TOKEN bash "$0" "$@"
fi
if [[ "$HIVE_RUNS" == masters ]]; then
  cd "$HOME"
  HIVE_EXCLUDED="$(python3 -c 'from scripts.swarm_v2.runtime.base import HIVE_LANES; print(",".join(sorted(HIVE_LANES)))')"
  export HIVE_EXCLUDED
fi
drop_master_inputs() {
  [[ -z "$masterless" ]] || python3 -m scripts.hive.master_services
}

if [[ -n "${HIVE_READY_FILE:-}" ]]; then
  rm -f -- "$HIVE_READY_FILE"
fi
umask 077
export AGENTIHOOKS_HOME="${AGENTIHOOKS_HOME:-$HOME/.agentihooks}"
drop_master_inputs
if [[ "$HIVE_RUNS" == masters ]]; then
  mkdir -p "$AGENTIHOOKS_HOME"
  python3 -m scripts.local_secret
  set -a
  . "$AGENTIHOOKS_HOME/local-servers.env"
  set +a
fi

if [[ -z "${HIVE_GITHUB_AUTH_MODE:-}" ]]; then
  if [[ -n "${GITHUB_APP_PRIVATE_KEY:-}" ]]; then
    HIVE_GITHUB_AUTH_MODE=app
  elif [[ -n "${GITHUB_TOKEN:-}" ]]; then
    HIVE_GITHUB_AUTH_MODE=token
  fi
fi
if [[ -n "${HIVE_GITHUB_AUTH_MODE:-}" ]]; then
  export HIVE_GITHUB_AUTH_MODE
  if [[ "${AGENTIHOOKS_GITHUB_AUTH_READY:-}" != 1 ]]; then
    exec python3 -m scripts.github_app_cli exec bash "$0" "$@"
  fi
fi
if [[ "$HIVE_RUNS" == masters ]]; then
  coproc HOLD { exec python3 -m scripts.local_secret hold; }
  exec {hold_out}<&"${HOLD[0]}"
  read -r -u "$hold_out" || { echo 'worker-hive: the ports of the masters servers are not held' >&2; exit 1; }
fi
export HIVE_REPO_ROOT="${HIVE_REPO_ROOT:-$HOME/dev}"
mkdir -p "$AGENTIHOOKS_HOME" "$HIVE_REPO_ROOT" "$HOME/dev/tcc-ecosystem"
if [[ -n "${HIVE_BRAIN_BINDING_FILE:-}" ]]; then
  mkdir -p "$AGENTIHOOKS_HOME/swarm"
  install -m 0600 "$HIVE_BRAIN_BINDING_FILE" "$AGENTIHOOKS_HOME/swarm/brain-binding.json.next"
  mv -f "$AGENTIHOOKS_HOME/swarm/brain-binding.json.next" "$AGENTIHOOKS_HOME/swarm/brain-binding.json"
fi
venv="$HOME/dev/tcc-ecosystem/.venv"
[[ -e "$venv" && ! -L "$venv" ]] || ln -sfn "$(python3 -c 'import sys; print(sys.prefix)')" "$venv"
git config --global user.name >/dev/null || git config --global user.name "agentihooks hive"
git config --global user.email >/dev/null || git config --global user.email agentihooks-hive@users.noreply.github.com
git config --global credential.https://github.com.helper \
  "!$(command -v python3) -P -m scripts.github_app_cli credential"
if [[ "${HIVE_GITHUB_AUTH_MODE:-}" == app ]]; then
  token_file="$AGENTIHOOKS_HOME/github-token"
  python3 -m scripts.github_app_cli token > "$token_file.next"
  mv "$token_file.next" "$token_file"
fi
python3 - <<'PY'
import json, os, re, subprocess, sys
from pathlib import Path

from scripts.hive.repo_maintenance import recover

root = Path(os.environ['HIVE_REPO_ROOT'])
for repo in json.loads(os.environ.get('HIVE_REPOSITORIES', '[]')):
    name = repo['name']
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]*', name):
        raise SystemExit('repository name must be a single directory name')
    target = root / name
    try:
        if not (target / '.git').is_dir():
            subprocess.run(['git', 'clone', '--branch', repo.get('ref', 'dev'), '--', repo['url'], str(target)], check=True)
        else:
            recover(target)
    except (OSError, subprocess.SubprocessError) as exc:
        print(f'worker-hive: repository {name} is not held ({type(exc).__name__}); the hive starts without it', file=sys.stderr)
PY
bundle_dir="$HIVE_REPO_ROOT/agentihooks-bundle"
if [[ -n "${HIVE_BUNDLE_URL:-}" && ! -d "$bundle_dir/.git" ]]; then
  git clone --branch "${HIVE_BUNDLE_REF:-dev}" -- "$HIVE_BUNDLE_URL" "$bundle_dir" \
    || echo "worker-hive: bundle clone failed; init runs on the package roles alone" >&2
elif [[ -n "${HIVE_BUNDLE_URL:-}" ]]; then
  git -C "$bundle_dir" pull --ff-only -- "$HIVE_BUNDLE_URL" "${HIVE_BUNDLE_REF:-dev}" \
    || echo "worker-hive: bundle fast forward failed; init runs on the kept clone" >&2
fi

python3 - <<'PY'
import os, re, shlex, sys
from pathlib import Path

keep = re.compile(r'^(AH_|AGENTIHOOKS_|HIVE_|SWARM_|LANGFUSE_|BRAIN_|MCP_KEY_|KB_ROUTER_TOKEN|MCP_PROXY_API_KEY|SSL_CERT_FILE|CI_LAB_URL$)')
tick_only = {'SWARM_SECRET', 'AGENTIHOOKS_LEDGER_AGENT_TOKEN'}
kept = {k: v for k, v in sorted(os.environ.items()) if keep.match(k) and k not in tick_only and '\n' not in v}
for k in [k for k, v in kept.items() if "'" in v or '\\' in v]:
    print(f'worker-hive: {k} holds a quote or backslash, which python-dotenv cannot read back; left out', file=sys.stderr)
    del kept[k]
lines = [f'{k}={shlex.quote(v)}' for k, v in kept.items()]
target = Path(os.environ['AGENTIHOOKS_HOME']) / 'hive-container.env'
target.write_text('\n'.join(lines) + '\n')
target.chmod(0o600)
PY
if [[ -n "${HIVE_SSH_AUTHORIZED_KEYS_FILE:-}" ]]; then
  sshd="${HIVE_SSHD:-/usr/sbin/sshd}"
  ssh_state="$AGENTIHOOKS_HOME/ssh"
  mkdir -p "$ssh_state"
  if [[ -n "${HIVE_SSH_HOST_KEY_FILE:-}" ]]; then
    install -m 0600 "$HIVE_SSH_HOST_KEY_FILE" "$ssh_state/host_key"
  elif [[ ! -f "$ssh_state/host_key" ]]; then
    ssh-keygen -q -t ed25519 -N '' -f "$ssh_state/host_key"
  fi
  # StrictModes off: the keys come from a read-only Secret mount the worker cannot write.
  cat > "$ssh_state/sshd_config" <<EOF
Port ${HIVE_SSH_PORT:-2222}
ListenAddress 0.0.0.0
HostKey $ssh_state/host_key
PidFile none
AuthorizedKeysFile $HIVE_SSH_AUTHORIZED_KEYS_FILE
AllowUsers $(id -un)
PubkeyAuthentication yes
PasswordAuthentication no
KbdInteractiveAuthentication no
UsePAM no
StrictModes no
PermitRootLogin no
X11Forwarding no
AllowTcpForwarding no
AllowAgentForwarding no
GatewayPorts no
PermitTunnel no
PermitUserEnvironment no
SetEnv PATH=/opt/venv/bin:$HOME/.local/bin:/usr/local/bin:/usr/bin:/bin NPM_CONFIG_PREFIX=$HOME/.local AGENTIHOOKS_HOME=$AGENTIHOOKS_HOME
LogLevel VERBOSE
EOF
  "$sshd" -t -f "$ssh_state/sshd_config"
  [[ "$HIVE_RUNS" != masters ]] || python3 -m scripts.local_secret "${HIVE_SSH_PORT:-2222}"
  "$sshd" -D -e -f "$ssh_state/sshd_config" &
  sshd_pid=$!
  sleep 1
  kill -0 "$sshd_pid"
fi
ledger_credential() {
  grep -m1 '^AGENTIHOOKS_HIVE_LEDGER_CREDENTIAL=' "$1" 2>/dev/null || true
}
if [[ -n "${HIVE_CREDENTIAL_FILE:-}" ]]; then
  if [[ ! -f "$AGENTIHOOKS_HOME/hive.env" ]] \
    || [[ "$(ledger_credential "$HIVE_CREDENTIAL_FILE")" != "$(ledger_credential "$AGENTIHOOKS_HOME/hive.env")" ]]; then
    install -m 0600 "$HIVE_CREDENTIAL_FILE" "$AGENTIHOOKS_HOME/hive.env"
  fi
elif [[ ! -f "$AGENTIHOOKS_HOME/hive.env" ]]; then
  wait_s="${HIVE_DELIVERY_WAIT_S:-900}"
  deadline=$(( $(date +%s) + wait_s ))
  until [[ -f "$AGENTIHOOKS_HOME/hive.env" ]]; do
    if (( $(date +%s) >= deadline )); then
      echo "worker-hive: no member credential was delivered within ${wait_s}s; run agentihooks hive add from the UI hive" >&2
      exit 1
    fi
    sleep 2
  done
fi
drop_master_inputs
if [[ -n "${AGENTIHOOKS_HIVE_URL:-}" ]]; then
  # hive refresh from an ssh shell has no pod environment, so it reads the endpoint from hive.env.
  python3 - <<'PY'
import os
from pathlib import Path

saved = Path(os.environ['AGENTIHOOKS_HOME']) / 'hive.env'
kept = [line for line in saved.read_text().splitlines() if not line.startswith('AGENTIHOOKS_HIVE_URL=')]
saved.write_text('\n'.join([f"AGENTIHOOKS_HIVE_URL={os.environ['AGENTIHOOKS_HIVE_URL']}", *kept]) + '\n')
PY
fi
# Join and agents trust the system roots beside the mounted CA; init rewrites the file, so it is placed twice.
place_ledger_ca() {
  if [[ -n "${LEDGER_CA_PEM:-}" ]]; then
    python3 - <<'PY'
import os, ssl
from pathlib import Path

from scripts.swarm_ledger import ledger_ca

roots = ssl.get_default_verify_paths().cafile
if not roots:
    raise SystemExit('worker-hive: no system CA file to keep beside LEDGER_CA_PEM')
system = Path(roots).read_text()
if ledger_ca.place(Path(os.environ['AGENTIHOOKS_HOME']), system.rstrip() + '\n' + os.environ['LEDGER_CA_PEM'].strip() + '\n') is None:
    raise SystemExit('worker-hive: LEDGER_CA_PEM holds no valid certificate')
PY
  fi
}
place_ledger_ca
env -u LEDGER_CA_PEM agentihooks hive join --wait "$AGENTIHOOKS_HOME/hive.env"
bundle=()
[[ -n "${HIVE_BUNDLE_URL:-}" && -d "$bundle_dir/.git" ]] && bundle=(--bundle "$bundle_dir")
install_env=(env -u CLAUDE_CONFIG_DIR -u CODEX_HOME -u COPILOT_HOME AGENTIHOOKS_SWARM= AGENTIHOOKS_PROFILE=)
"${install_env[@]}" python3 -m scripts.hive.linked_profiles
worker_profile="${AGENTIHOOKS_PROFILE:-default}"
if (( ${#bundle[@]} )) && ! "${install_env[@]}" agentihooks init "${bundle[@]}" --profile "$worker_profile" --exact-profile; then
  echo "worker-hive: agentihooks init with the bundle failed; init runs on the package roles alone" >&2
  bundle=()
fi
if (( ! ${#bundle[@]} )); then
  agentihooks bundle unlink
  "${install_env[@]}" agentihooks init --profile "$worker_profile" --exact-profile
fi
WORKER_INSTALL_PROFILE="$worker_profile" "${install_env[@]}" python3 - <<'PY'
import os
import re
import subprocess
import sys

result = subprocess.run(['agentihooks', '--query'], capture_output=True, text=True)
if result.returncode:
    print('worker-hive: profile query failed', file=sys.stderr)
    raise SystemExit(result.returncode)
expected = [name.strip() for name in os.environ['WORKER_INSTALL_PROFILE'].split(',')]
records = [record.strip() for record in result.stdout.splitlines()
           if not re.fullmatch(r'(?:(?:claude|codex|copilot): )?settings: .+', record.strip())]
if not records:
    raise SystemExit('worker-hive: profile query returned no installed profile')
for record in records:
    match = re.fullmatch(r'(?:(?:claude|codex|copilot): )?(?:chain: \[([^\]]+)\]|([^\s,\[\]]+)) \(global\)', record)
    installed = [name.strip() for name in (match.group(1) or match.group(2)).split(',')] if match else []
    if installed != expected:
        raise SystemExit('worker-hive: installed profile does not match the hive environment')
PY
agentihooks herdr configure
agentihooks herdr check
place_ledger_ca
unset LEDGER_CA_PEM
agentihooks deps ensure \
  || echo "worker-hive: agentihooks deps ensure failed; each launch retries the bundle dependencies" >&2
services_retry=()
if [[ -z "$masterless" ]] && ! python3 -m scripts.hive.master_services "${master_services[@]}"; then
  echo "worker-hive: a declared master service is not restored; the hive is not ready until a retry restores it" >&2
  python3 -m scripts.hive.master_services --retry "${master_services[@]}" &
  services_retry=("$!")
fi
member="$(python3 -c 'import hooks.config; from scripts.swarm.commands import hive_id; print(hive_id())')"
names_pods="$(python3 -c 'import hooks.config; from scripts.hive import pod_identity; print(pod_identity.enabled())')"
start_flags=(--keep)
set_args=(ui=no ephemeral=yes)
if [[ "$names_pods" == True ]]; then start_flags+=(--started); else set_args+=(draining=no); fi
set_args+=("excluded=${HIVE_EXCLUDED-master}" "master-swarms=${HIVE_MASTER_SWARMS-}" "prefer=${HIVE_PREFER-}")
[[ -n "${HIVE_CAPABILITIES+set}" ]] && set_args+=("capabilities=${HIVE_CAPABILITIES}")
[[ -n "${HIVE_PINNED:-}" ]] && set_args+=("pinned=${HIVE_PINNED}")
[[ -n "${HIVE_NAME:-}" ]] && set_args+=("made-as=${HIVE_NAME}")
agentihooks hive set --wait "${start_flags[@]}" --reason "the worker started" "$member" "${set_args[@]}"
cap_args=("max-agents=${HIVE_MAX_AGENTS:-auto}")
[[ "$HIVE_RUNS" != masters ]] || cap_args+=("excluded=$HIVE_EXCLUDED")
agentihooks hive set --wait --reason "the chart sets the agent cap" "$member" "${cap_args[@]}"
supervise_writer() {
  trap 'kill "$(jobs -pr)" 2>/dev/null || true; wait 2>/dev/null || true' EXIT
  trap 'exit 0' TERM INT
  while true; do
    MALLOC_ARENA_MAX=2 agentihooks ledger writer serve &
    wait "$!" || true
    python3 -c 'from scripts.swarm_ledger.ledger_server import scheduled_wait; scheduled_wait(5, timeout=5)' &
    wait "$!" || true
  done
}
supervise_writer &
writer_supervisor=$!
agentihooks hive run &
hive_pid=$!
hold_watch=()
stop_children() {
  kill "$writer_supervisor" "$hive_pid" "${services_retry[@]}" "${hold_watch[@]}" 2>/dev/null || true
  wait "$writer_supervisor" "$hive_pid" "${services_retry[@]}" "${hold_watch[@]}" 2>/dev/null || true
}
trap stop_children EXIT
trap 'exit 143' TERM
trap 'exit 130' INT
if [[ "$HIVE_RUNS" == masters ]]; then
  { read -r -u "$hold_out" || true; echo 'worker-hive: the hold of the masters ports ended; the container ends with it' >&2; kill -TERM "$$"; } &
  hold_watch=("$!")
fi
wait "$hive_pid"
