#!/usr/bin/env bash
set -euo pipefail

umask 077
export HOME=/home/worker
export HIVE_HERDR_HOME="$HOME"
export AGENTIHOOKS_HOME="$HOME/.agentihooks"
export PATH=/opt/venv/bin:/usr/local/bin:/usr/bin:/bin
state="$HOME/.ssh"
mkdir -p "$state" "$AGENTIHOOKS_HOME"
install -m 0600 /run/herdr-server/host_key "$state/host_key"
install -m 0600 /run/herdr-client/worker_key "$HIVE_HERDR_IDENTITY_FILE"
install -m 0600 /run/herdr-client/known_hosts "$HIVE_HERDR_KNOWN_HOSTS_FILE"
cat > "$state/sshd_config" <<EOF
Port 2222
ListenAddress 0.0.0.0
HostKey $state/host_key
PidFile none
AuthorizedKeysFile /run/herdr-server/authorized_keys
AllowUsers worker
PubkeyAuthentication yes
PasswordAuthentication no
KbdInteractiveAuthentication no
UsePAM no
StrictModes no
PermitRootLogin no
DisableForwarding yes
PermitUserEnvironment no
SetEnv HOME=$HOME HIVE_HERDR_HOME=$HOME AGENTIHOOKS_HOME=$AGENTIHOOKS_HOME PATH=$PATH
LogLevel VERBOSE
EOF
/usr/sbin/sshd -t -f "$state/sshd_config"
pids=()
stop() {
  trap - EXIT TERM INT || true
  if [[ ${#pids[@]} -gt 0 ]]; then
    kill "${pids[@]}" 2>/dev/null || true
    wait "${pids[@]}" 2>/dev/null || true
  fi
}
trap stop EXIT
trap 'exit 143' TERM
trap 'exit 130' INT
/usr/sbin/sshd -D -e -f "$state/sshd_config" &
pids+=("$!")
/opt/venv/bin/python -m scripts.swarm_v2.herdr.hive_session --hive "$1" &
pids+=("$!")
wait -n "${pids[@]}"
exit 1
