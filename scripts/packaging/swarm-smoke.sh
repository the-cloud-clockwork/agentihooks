#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/../.."
export COMPOSE_PROJECT_NAME SWARM_PORT="${SWARM_PORT:-12765}"
COMPOSE_PROJECT_NAME="$(python3 -c 'import uuid; print("swarm-proof-" + uuid.uuid4().hex[:12])')"
trap 'docker compose down --volumes || true' EXIT
require_image() {
  bash scripts/packaging/pull-runtime-image.sh "$1" && return
  status=$?
  printf 'Swarm startup blocked: required image %s could not be pulled\n' "$1" >&2
  exit "$status"
}
require_image mirror.gcr.io/library/nats:2.15.4-alpine
require_image mirror.gcr.io/library/nginx:1.27-alpine
build=(--build)
if [[ -n "${SWARM_SMOKE_IMAGE:-}" ]]; then
  docker tag "$SWARM_SMOKE_IMAGE" ghcr.io/the-cloud-clockwork/agentihooks-swarm:dev
  build=(--no-build)
else
  require_image ghcr.io/the-cloud-clockwork/agentihooks-swarm:dev
fi
docker compose up --pull never "${build[@]}" --wait --wait-timeout 120
python3 - <<'PY'
import json
import os
import urllib.request
from html.parser import HTMLParser


class Assets(HTMLParser):
    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        url = attrs.get("src") if tag == "script" else attrs.get("href")
        if url and url.startswith("/static/"):
            with urllib.request.urlopen(base + url, timeout=5) as response:
                assert response.status == 200 and response.read()
                print(f"GET {url}: 200, page asset")

base = f"http://127.0.0.1:{os.environ.get('SWARM_PORT', '8765')}"
for route in ("/healthz", "/", "/api/v1/ledgers", "/logo.png", "/favicon.ico"):
    with urllib.request.urlopen(base + route, timeout=5) as response:
        body = response.read()
        assert response.status == 200
        if route == "/":
            assert b"<!doctype html>" in body.lower() and b"<title>HOME</title>" in body
            Assets().feed(body.decode())
            print(f"GET {route}: 200, ledger home HTML ({len(body)} bytes)")
        elif route in ("/logo.png", "/favicon.ico"):
            assert body.startswith(b"\x89PNG\r\n\x1a\n")
            print(f"GET {route}: 200, PNG ({len(body)} bytes)")
        else:
            print(f"GET {route}: 200, {json.loads(body)}")
payload = json.dumps({"capacity-box": {"height": 240}}).encode()
request = urllib.request.Request(base + "/api/v1/layout", data=payload, method="PUT", headers={"Content-Type": "application/json", "Origin": base})
with urllib.request.urlopen(request, timeout=5) as response:
    assert json.load(response)["data"]["capacity-box"]["height"] == 240
print("PUT /api/v1/layout: persisted height 240")
PY
docker compose exec -T swarm python -c 'import importlib.metadata as m, os; import hooks.observability.otel_delta; import tree_sitter_bash; from tree_sitter import Language, Parser; from fastmcp import Client; assert os.getuid() == 10001; packages = sorted(d.metadata["Name"] for d in m.distributions()); assert "playwright" not in set(packages); assert {"tree-sitter", "tree-sitter-bash"} <= set(packages); assert not Parser(Language(tree_sitter_bash.language())).parse(b"printf safe").root_node.has_error; assert {"opentelemetry-sdk", "opentelemetry-exporter-otlp-proto-http"} <= set(packages); print("reader imports: ready", "uid:", os.getuid(), "packages:", packages)'
docker compose exec -T swarm python -c 'from scripts.swarm.store import connect; store = connect(); print("store connection: ready")'
passed=""
for _ in {1..60}; do
  passed="$(docker compose logs --no-log-prefix controller | grep -F '"event": "controller_pass_end"' | grep -m 1 -F '"outcome": "ok"' || true)"
  [[ -n $passed ]] && break
  sleep 1
done
if [[ -z $passed ]] || docker compose ps --all --services | grep -i redis; then
  docker compose logs controller >&2
  printf 'the controller finished no pass on NATS, or the stack runs a Redis: %s\n' "$passed" >&2
  exit 1
fi
printf 'the controller finished a pass on NATS with no Redis in the stack: %s\n' "$passed"
docker compose up --pull never --force-recreate --no-deps --wait --wait-timeout 120 swarm
python3 - <<'PY'
import json
import os
import urllib.request

base = f"http://127.0.0.1:{os.environ.get('SWARM_PORT', '8765')}"
with urllib.request.urlopen(base + "/api/v1/layout", timeout=5) as response:
    assert json.load(response)["data"]["capacity-box"]["height"] == 240
print("After container recreation: persisted height 240")
PY
bash scripts/packaging/scheduler-cache-smoke.sh
printf 'Swarm container smoke passed\n'
