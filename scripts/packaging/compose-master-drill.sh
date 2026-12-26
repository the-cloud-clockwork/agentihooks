#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/../.."
run="compose-master-$(python3 -c 'import uuid; print(uuid.uuid4().hex[:12])')"
owned="label=com.docker.compose.project=$run"
export COMPOSE_PROJECT_NAME="$run" SWARM_PORT="${SWARM_PORT:-22765}"
cleanup() {
  docker compose down --volumes >/dev/null 2>&1 || true
}
trap cleanup EXIT

bash scripts/packaging/pull-runtime-image.sh mirror.gcr.io/library/nats:2.15.4-alpine
build=(--build)
if [[ -n "${SWARM_SMOKE_IMAGE:-}" ]]; then
  docker tag "$SWARM_SMOKE_IMAGE" ghcr.io/the-cloud-clockwork/agentihooks-swarm:dev
  build=(--no-build)
else
  bash scripts/packaging/pull-runtime-image.sh ghcr.io/the-cloud-clockwork/agentihooks-swarm:dev
fi
if ! docker compose up --pull never "${build[@]}" --wait --wait-timeout 180 nats swarm; then
  docker compose logs >&2
  exit 1
fi
printf 'stack up: nats and swarm healthy in project %s\n' "$run"

export SLUG="proof-ad0e11-master-1" LEDGER_HOST="127.0.0.1"
STAND_IN="$(cat <<'PY'
import json
import os
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from scripts.swarm.store import AgentRecord, SwarmConfig
from scripts.swarm.tick import Placed

STATE = Path(os.environ["MASTER_DRILL_STATE"])


class StandIn:
    def state(self) -> dict[str, list[Any]]:
        return json.loads(STATE.read_text())

    def live_names(self) -> set[str]:
        return set(self.state()["live"])

    def has_capacity(self, config: SwarmConfig) -> bool:
        return True

    def spawn(self, config: SwarmConfig, lane: str, name: str, task: dict[str, Any]) -> Placed:
        state = self.state()
        seated = {"live": [*state["live"], name], "launched": [*state["launched"], name]}
        STATE.write_text(json.dumps({**seated, "by": [*state["by"], os.getpid()]}))
        return Placed(pane_id=f"pane-{name}", harness="claude", account="login", route_kind="master-login")

    def reported(self, agent: AgentRecord) -> bool:
        return agent.name in self.live_names()

    def retire(self, agent: AgentRecord, homes: Sequence[Path] = ()) -> bool:
        state = self.state()
        STATE.write_text(json.dumps({**state, "live": [name for name in state["live"] if name != agent.name]}))
        return True


if __name__ == "__main__":
    from scripts.swarm import master_tick_launch
    from scripts.swarm.store import connect

    master_tick_launch.run(connect(), sys.argv[1], sys.argv[2], StandIn)
PY
)"
docker compose exec -T swarm sh -c 'mkdir -p /tmp/master-drill && cat > /tmp/master-drill/master_drill_stand_in.py' \
  <<<"$STAND_IN"
DRILL="$(cat <<'PY'
import json
import os
import sys
import time

from master_drill_stand_in import STATE, StandIn
from scripts.swarm import controller, lease, master_drill, master_tick_launch
from scripts.swarm.commands import hive_id
from scripts.swarm.ledger_client import LedgerClient
from scripts.swarm.store import MASTER, AgentRecord, SwarmConfig, connect
from scripts.swarm_ledger.new_ledger import create
from scripts.swarm_v2 import front_door
from scripts.tick.steps import masters

OLD = "master@ad0e11-0001"
store, slug, ledger = connect(), os.environ["SLUG"], LedgerClient(service=True)
STATE.write_text(json.dumps({"live": [OLD], "launched": [], "by": []}))
create(slug, {"title": "Master drill", "phases": [{"title": "Force a master into an empty front door seat"}], "tasks": []}, "swarm")
store.create(SwarmConfig(slug, "/data", max_eng=0, max_ci=0, max_plan=0, scratch=True))
store.update(slug, state="running")
now = int(time.time() * 1000)
seat = front_door.seat(slug)
store.put_agent(slug, AgentRecord(OLD, MASTER, MASTER, started_at=now - 3_600_000, state="working", seat=seat,
                                  pane_id="pane-old", harness="claude", route_kind="master-login"))
held = lease.acquire(store, slug, hive_id()) or lease.current(store, slug)
stand_in = StandIn()
runtime = controller.FencedRuntime(store, slug, held, stand_in, controller.LOCAL)
master_tick_launch.MODULE = "master_drill_stand_in"
drill = master_drill.Drill(store, slug, ledger, runtime, {"tasks": ledger.tasks(slug)}, now, masters._night_watch)
record = master_drill.run(drill)
state = stand_in.state()
log = master_tick_launch.SWARM_HOME / slug / "master-tick-launch.log"
print(log.read_text() if log.exists() else "the detached child wrote no log", file=sys.stderr)
print(json.dumps({**record, "launched": state["launched"], "launched_by": state["by"], "drill": os.getpid()}))
PY
)"
record="$(docker compose exec -T -e SLUG -e LEDGER_HOST -e PYTHONPATH=/tmp/master-drill \
  -e MASTER_DRILL_STATE=/tmp/master-drill/state.json swarm python - <<<"$DRILL")"
printf 'master drill record: %s\n' "$record"
python3 - "$record" <<'PY'
import json
import sys

record = json.loads(sys.argv[1])
assert record["retired"] == ["master@ad0e11-0001"], record["retired"]
assert record["successor"] in record["launched"] and record["successor"] != "master@ad0e11-0001", record
assert record["launched_by"] and record["drill"] not in record["launched_by"], record
assert record["seated_minute"] is not None and record["seated_minute"] <= 30, record["seated_minute"]
assert (record["route"], record["recovered"]) == ("claude ai login", True), record
print(f"successor {record['successor']} held the front door seat at minute {record['seated_minute']}")
PY

cleanup
left="$(docker ps --all --quiet --filter "$owned")$(docker volume ls --quiet --filter "$owned")"
left+="$(docker network ls --quiet --filter "$owned")"
if [[ -n "$left" ]]; then
  printf 'the stack left containers, volumes or networks behind: %s\n' "$left" >&2
  exit 1
fi
printf 'stack removed with its volumes and network\n'
printf 'Master drill passed: the emptied front door seat got a master forced up on the claude ai login within thirty minutes\n'
