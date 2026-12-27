#!/usr/bin/env bash
set -euo pipefail

release=$1
pod="$release-stream-keeper-0"
log=""
for _ in {1..60}; do
  log="$(kubectl logs "$pod" -c stream-keeper 2>/dev/null || true)"
  [[ $log == *'"step": "first look"'* ]] && break
  sleep 1
done
restarts="$(kubectl get pod "$pod" -o jsonpath='{.status.containerStatuses[0].restartCount}')"
pages="$(kubectl exec "$pod" -c stream-keeper -- python -c '
import json, urllib.error, urllib.request
monitor = [*json.load(open("/etc/keeper/settings.json"))["monitors"].values()][0]
found = []
for path in ("/jsz", "/raftz"):
    try:
        found.append(f"{path} {urllib.request.urlopen(monitor + path, timeout=5).status}")
    except urllib.error.HTTPError as error:
        found.append(f"{path} {error.code}")
print(", ".join(found))
')"
if [[ $log != *'"step": "started", "look_only": true'* || $log != *'"step": "first look"'* || $log == *'look failed'* || $restarts != 0 || $pages != "/jsz 200,"* ]]; then
  printf 'the stream keeper did not look at the message server: %s restarts, pages %s\n%s\n' "$restarts" "$pages" "$log" >&2
  exit 1
fi
printf 'the stream keeper runs on the chart image and only looks; from its pod the monitor of its settings answers: %s\n' "$pages"
