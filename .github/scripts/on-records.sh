#!/usr/bin/env bash
set -euo pipefail

[[ $# -ge 2 ]] || { echo "usage: on-records.sh HOME COMMAND..." >&2; exit 2; }
home="$1"
shift
mkdir -p "$home/root-bus" "$home/nats"
nats-server -js -a 127.0.0.1 -p -1 -sd "$home/nats" --ports_file_dir "$home/nats" >"$home/nats/server.log" 2>&1 &
server=$!
stop() {
  kill "$server" 2>/dev/null || true
  wait "$server" 2>/dev/null || true
}
trap stop EXIT
url=""
for _ in {1..100}; do
  url=$(grep -oE 'nats://[^"]+' "$home/nats/nats-server_$server.ports" 2>/dev/null | head -n 1 || true)
  [[ -z "$url" ]] || break
  sleep 0.1
done
[[ -n "$url" ]] || { cat "$home/nats/server.log" >&2; echo "nats-server did not listen within 10 seconds" >&2; exit 1; }
printf 'AGENTIHOOKS_BUS=nats\nAGENTIHOOKS_BUS_URL=%s\nAGENTIHOOKS_BUS_BIND=1\n' "$url" >"$home/root-bus/bus.env"
unset REDIS_URL AGENTIHOOKS_SWARM_REDIS_URL AGENTIHOOKS_HIVE_REDIS_URL
AGENTIHOOKS_HOME="$home" AGENTIHOOKS_SWARM_STORE=records AGENTIHOOKS_SWARM_STORE_CREATE=1 "$@"
