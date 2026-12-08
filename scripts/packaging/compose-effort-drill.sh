#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/../.."
run="compose-effort-$(python3 -c 'import uuid; print(uuid.uuid4().hex[:12])')"
owned="label=com.docker.compose.project=$run"
export COMPOSE_PROJECT_NAME="$run" SWARM_PORT="${SWARM_PORT:-32765}" SWARM_REDIS_PORT="${SWARM_REDIS_PORT:-32379}"
SWARM_REDIS_PASSWORD="$(python3 -c 'import secrets; print(secrets.token_urlsafe())')"
export SWARM_REDIS_PASSWORD
cleanup() {
  docker compose down --volumes >/dev/null 2>&1 || true
}
trap cleanup EXIT

bash scripts/packaging/pull-runtime-image.sh mirror.gcr.io/library/redis:7
bash scripts/packaging/pull-runtime-image.sh mirror.gcr.io/library/nats:2.15.1-alpine
build=(--build)
if [[ -n "${SWARM_SMOKE_IMAGE:-}" ]]; then
  docker tag "$SWARM_SMOKE_IMAGE" ghcr.io/the-cloud-clockwork/agentihooks-swarm:dev
  build=(--no-build)
else
  bash scripts/packaging/pull-runtime-image.sh ghcr.io/the-cloud-clockwork/agentihooks-swarm:dev
fi
if ! docker compose up --pull never "${build[@]}" --wait --wait-timeout 180 redis nats swarm; then
  docker compose logs >&2
  exit 1
fi
printf 'stack up: redis, nats and swarm healthy in project %s\n' "$run"

export SLUG="proof-ad0e11-effort-1"
DRILL="$(cat <<'PY'
import json
import os

from scripts.handoff import envelope
from scripts.swarm import effort_range, runtime, successor_fill
from scripts.swarm.store import MASTER, AgentRecord, SwarmConfig, connect
from scripts.swarm_v2 import front_door

store, slug = connect(), os.environ["SLUG"]
store.create(SwarmConfig(slug, "/data", max_eng=0, max_ci=0, max_plan=0, scratch=True))
config = store.config(slug)


def launched(lane: str, seat: str) -> str:
    agent = AgentRecord(f"{lane}@ad0e11-0001", lane, "t1", seat=f"{seat}@{slug}", harness="claude",
                        profile="engineer", model="opus", effort="xhigh", state="working")
    store.put_agent(slug, agent)
    saved = successor_fill.task({"id": "t1", "handoff_envelope": {"launch": envelope._launch(store, slug, agent)}},
                                config, lane)["handoff_envelope"]["launch"]
    bounds = effort_range.bounds(config, lane, front_door.holds(slug, agent.seat))
    try:
        flags = runtime._model_args("claude", {"model": saved["model"], "effort": saved["effort"]}, {},
                                    bounds, preserve=runtime.preserves_effort(True, lane))
    except runtime.SpawnError as refused:
        return f"refused: {refused}"
    child = {"AGENTIHOOKS_SWARM_LANE": lane, effort_range.VARIABLE: ":".join(bounds)}
    args = effort_range.launch_args("claude", flags, child)
    return args[args.index("--effort") + 1]


print(json.dumps({"range": [config.effort_min, config.effort_max], "eng": launched("eng", "eng-1"),
                  "ci": launched("ci", "ci-1"), "second_master": launched(MASTER, "master-2"),
                  "front_door": launched(MASTER, MASTER)}))
PY
)"
record="$(docker compose exec -T -e SLUG swarm python - <<<"$DRILL")"
printf 'effort drill record: %s\n' "$record"
python3 - "$record" <<'PY'
import json
import sys

record = json.loads(sys.argv[1])
assert record["range"] == ["medium", "high"], record
for seat in ("eng", "ci", "second_master"):
    assert record[seat] in ("low", "medium", "high"), (seat, record)
assert record["front_door"] == "xhigh", record
print(f"successors with a saved xhigh launched at eng {record['eng']}, ci {record['ci']}, second master {record['second_master']}")
PY

cleanup
left="$(docker ps --all --quiet --filter "$owned")$(docker volume ls --quiet --filter "$owned")"
left+="$(docker network ls --quiet --filter "$owned")"
if [[ -n "$left" ]]; then
  printf 'the stack left containers, volumes or networks behind: %s\n' "$left" >&2
  exit 1
fi
printf 'stack removed with its volumes and network\n'
printf 'Effort drill passed: lane and second master successors with a saved xhigh launched at high or lower, the front door master at xhigh\n'
