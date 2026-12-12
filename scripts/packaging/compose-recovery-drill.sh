#!/usr/bin/env bash
set -euo pipefail

cd "$(dirname "$0")/../.."
run="compose-recovery-$(python3 -c 'import uuid; print(uuid.uuid4().hex[:12])')"
owned="label=com.docker.compose.project=$run"
export COMPOSE_PROJECT_NAME="$run" SWARM_PORT="${SWARM_PORT:-38765}" SWARM_REDIS_PORT="${SWARM_REDIS_PORT:-36379}"
SWARM_REDIS_PASSWORD="$(python3 -c 'import secrets; print(secrets.token_urlsafe())')"
export SWARM_REDIS_PASSWORD
nats_image=mirror.gcr.io/library/nats:2.15.1-alpine
backup="$(mktemp -d -p "${RUNNER_TEMP:-${TMPDIR:-/tmp}}")"
cleanup() {
  docker compose down --volumes >/dev/null 2>&1 || true
  rm -rf "$backup" || true
}
trap cleanup EXIT
mark=$SECONDS
lap() {
  printf 'Recovery drill %s: %ss\n' "$1" "$((SECONDS - mark))"
  mark=$SECONDS
}

bash scripts/packaging/pull-runtime-image.sh mirror.gcr.io/library/redis:7
bash scripts/packaging/pull-runtime-image.sh "$nats_image"
build=(--build)
if [[ -n "${SWARM_SMOKE_IMAGE:-}" ]]; then
  docker tag "$SWARM_SMOKE_IMAGE" ghcr.io/the-cloud-clockwork/agentihooks-swarm:dev
  build=(--no-build)
else
  bash scripts/packaging/pull-runtime-image.sh ghcr.io/the-cloud-clockwork/agentihooks-swarm:dev
fi
up() {
  if ! docker compose up --pull never "${build[@]}" --wait --wait-timeout 180 "$@"; then
    docker compose logs >&2
    exit 1
  fi
}
lap 'image preparation'
up redis nats swarm
lap 'stack start'
printf 'stack up: redis, nats and swarm healthy in project %s\n' "$run"

export SLUG="recovery-drill" LEDGER_HOST="127.0.0.1"
DRILL="$(cat <<'PY'
import contextlib
import json
import os
import subprocess
import sys
import time
from dataclasses import replace
from types import SimpleNamespace

from scripts.events.config import BusConfig
from scripts.events.envelope import Envelope
from scripts.events.factory import open_bus
from scripts.hive import execution_events, presence, registry, reports
from scripts.hive.spoke import Spoke, SpokeConfig
from scripts.hub import exits, runner
from scripts.swarm import capacity, freeze, readiness
from scripts.swarm.ledger_client import LedgerClient
from scripts.swarm.store import AgentRecord, SwarmConfig, connect
from scripts.swarm_ledger.new_ledger import create
from scripts.swarm_ledger.repository import hierarchy
from scripts.swarm_v2.runtime.base import Outcome, SpawnRequest, Status

TASKS = ("t1", "t2", "t3", "t4", "t5", "t6")
HIVE = "recovery-hive"
LAUNCHES = "/data/recovery-launches.jsonl"
REPORTS = "/data/recovery-reports.jsonl"
FETCH_MS = 100
store, slug, ledger = connect(), os.environ["SLUG"], LedgerClient(service=True)


def view():
    config, doc = store.config(slug), ledger.state(slug)
    return readiness.Snapshot(
        slug,
        {task["id"]: task for task in doc["tasks"]},
        doc,
        hierarchy.project(doc)[0],
        freeze.fix_phase(config),
        lambda task_id: store.claimant(slug, task_id) is not None,
        lambda task: True,
    )


def seed(offered: list[str]) -> list[str]:
    tasks = [
        {"title": f"Drill task {n}", "phase": "p1", "lane": "eng", "description": (
            "The stand in hive takes this drill task from its offer on NATS, and the stand in agent finishes it or "
            "dies around a cold JetStream backup and restore while the hub reopens or settles it from the recorded "
            "state. Done when the hub settles this task to done with every launch it recorded exited.")}
        for n in range(1, len(TASKS) + 1)
    ]
    create(slug, {"title": "Recovery drill", "phases": [{"title": "Survive a JetStream restore"}], "tasks": tasks}, "swarm")
    store.create(SwarmConfig(slug, "/data", len(TASKS), 1, engine="events"))
    for task in TASKS:
        ledger.update_task(slug, task, {"kind": "ops"})
    current = view()
    current = replace(current, rows={task: current.rows[task] for task in offered})
    bus = open_bus(BusConfig.from_environ())
    placed = readiness.publish(bus, current, int(time.time() * 1000))
    bus.close()
    assert placed == [f"ready:{slug}:{task}:0" for task in offered], placed
    return placed


class Tasks:
    def request(self, event):
        name = store.next_name(slug, "eng")
        at = int(time.time() * 1000)
        assert store.claim(slug, event.key, name, 600_000)
        seat = f"eng-{len(launched()) + 1}@{slug}"
        agent = store.start_execution(
            slug, AgentRecord(name, "eng", event.key, seat=seat, started_at=at, hive=HIVE, runtime_target={"host_id": HIVE})
        )
        store.seats.occupy(agent.seat, name, at)
        ledger.update_task(slug, event.key, {"state": "claimed", "claimed_by": name})
        generation = ledger.task(slug, event.key)["claim_generation"]
        with open(LAUNCHES, "a") as launches:
            launches.write(json.dumps({"task": event.key, "name": name, "generation": agent.generation}) + "\n")
        task = {"id": event.key, "execution_id": agent.execution_id,
                "execution_generation": agent.generation, "claim_generation": generation}
        return SpawnRequest(store.config(slug), "eng", name, task)

    def reopen(self, event, refused=""):
        return None

    def launched(self, event: Envelope, placed: SimpleNamespace) -> None:
        with open(REPORTS, "a") as sink:
            sink.write(json.dumps([event.key, placed.harness]) + "\n")


class StandIn:
    def spawn(self, request):
        return Outcome("spawn", Status.OK, "recovery", SimpleNamespace(pane_id=f"pane-{request.name}", harness="claude", account="", launched_at=0))


def free_seat(environ: dict[str, str], now: float, refresh: bool = False, redis: object = None) -> list[capacity.Account]:
    return [capacity.Account("claude", "claude-free", "OPEN", 0, None, 90, 6)]


def launched():
    if not os.path.exists(LAUNCHES):
        return []
    with open(LAUNCHES) as launches:
        return [json.loads(line) for line in launches if line.strip()]


def unreported() -> list[str]:
    """The drill's tasks with fewer claude launch reports from the spoke than launches."""
    reported = []
    if os.path.exists(REPORTS):
        with open(REPORTS) as found:
            reported = [json.loads(line) for line in found if line.strip()]
    launches = [launch["task"] for launch in launched()]
    return [task for task in TASKS if reported.count([task, "claude"]) < launches.count(task)]


def take(count: int) -> dict[str, list[str]]:
    before = len(launched())
    bus = open_bus(BusConfig.from_environ())
    spoke = Spoke(SpokeConfig(store.config(slug), "eng", HIVE, accounts=free_seat), bus, StandIn(), Tasks(),
                  measure=lambda: {"cpus": 8, "load5": 0.0}, view=view)
    outcomes, idle = [], 0
    while len(launched()) - before < count and idle < 5:
        outcomes.append(spoke.poll(1_000))
        idle = idle + 1 if outcomes[-1] in ("empty", "held") else 0
    bus.close()
    took = [launch["task"] for launch in launched()[before:]]
    if len(took) < count:
        sys.exit(f"the hive took {took} of {count} offers before its polls went idle: {outcomes}")
    return {"took": took, "outcomes": outcomes}


def exit_report(agents):
    executions = {agent.execution_id: {"slug": slug, "name": agent.name, "generation": agent.generation,
                                       "pane": {"state": "exited"}} for agent in agents}
    live = [agent.pane_id for agent in store.agents(slug) if agent.state != "finished" and agent not in agents]
    report = {"observed_at": int(time.time() * 1000), "pane_ids": live, "executions": executions}
    store.redis.sadd(registry.INDEX, HIVE)
    store.redis.set(reports.key(HIVE), json.dumps(report))
    bus = open_bus(BusConfig.from_environ())
    exits.serve(bus)
    execution_events.publish(bus, HIVE, report)
    bus.close()
    return sorted(agent.task for agent in agents)


def done(tasks):
    agents = [agent for agent in store.agents(slug) if agent.task in tasks and agent.state != "finished"]
    for agent in agents:
        subprocess.run(
            ["agentihooks", "swarm", slug, "done", "--command", "recovery drill", "--output", f"{agent.task} finished"],
            env={**os.environ, "AGENTIHOOKS_AGENT_NAME": agent.name}, check=True, stdout=sys.stderr,
        )
    return exit_report(agents)


def die(tasks):
    return exit_report([agent for agent in store.agents(slug) if agent.task in tasks and agent.state != "finished"])


def recorded(bus, launch):
    start = bus.state(execution_events.STARTS).get(execution_events.identity(slug, launch["name"], launch["generation"]))
    event = json.loads(start.value) if start else None
    claim = bus.state("spoke-work").get(event["data"]["claim_key"]) if event else None
    return json.loads(claim.value)["state"] if claim else "unrecorded"


def state():
    rows = {task["id"]: task for task in ledger.state(slug)["tasks"]}
    launches = launched()
    bus = open_bus(BusConfig.from_environ())
    found = {
        task: {
            "ledger": rows[task]["state"],
            "claim": store.claimant(slug, task),
            "launches": sum(launch["task"] == task for launch in launches),
            "jetstream": [recorded(bus, launch) for launch in launches if launch["task"] == task],
        }
        for task in TASKS
    }
    bus.close()
    return {"tasks": found, "agents": sorted(agent.task for agent in store.agents(slug) if agent.state != "finished"),
            "unreported": unreported()}


class QuickPass(runner.HubRunner):
    def run_once(self, batch=runner.BATCH, timeout_ms=FETCH_MS):
        return super().run_once(batch, timeout_ms=timeout_ms)


def hub():
    runner.HubRunner = QuickPass
    with contextlib.redirect_stdout(sys.stderr):
        runner.main(["run", "--once"])
    return state()


def beat():
    bus = open_bus(BusConfig.from_environ())
    presence.beat(bus, HIVE, int(time.time() * 1000))
    bus.close()
    return HIVE


step, args = sys.argv[1], sys.argv[2:]
result = {"seed": lambda: seed(args), "take": lambda: take(int(args[0])), "done": lambda: done(args),
          "die": lambda: die(args), "beat": beat, "state": state, "pass": hub}[step]()
print(json.dumps(result))
PY
)"
drill() {
  docker compose exec -T -e SLUG -e LEDGER_HOST swarm python - "$@" <<<"$DRILL"
}
volume() {
  docker run --rm --entrypoint sh -v "${run}_nats-data:/data" -v "$backup:/backup" "$nats_image" -c "$1"
}

settle() {
  local deadline=$((SECONDS + 150))
  while ((SECONDS < deadline)); do
    found="$(drill pass)"
    local missing=0 want
    for want in "$@"; do
      [[ $found == *"$want"* ]] || missing=1
    done
    ((missing)) || return 0
    sleep 1
  done
  printf 'the hub never reached %s; the ledger against the recorded state: %s\n' "$*" "$found" >&2
  docker compose logs swarm >&2
  exit 1
}

printf 'offered before the backup: %s\n' "$(drill seed t1 t2 t3 t4 t5)"
took="$(drill take 3)"
printf 'hive took before the backup: %s\n' "$took"
lap 'first offers'

docker compose stop nats >/dev/null
volume 'tar -C /data -cf /backup/jetstream.tar .'
up nats
printf 'JetStream backed up cold from the stopped NATS volume: %s bytes\n' "$(stat -c %s "$backup/jetstream.tar")"
lap 'backup'

printf 'done after the backup: %s\n' "$(drill done t1)"
settle '"t1": {"ledger": "done"'
took="$(drill take 2)"
printf 'hive took after the backup: %s\n' "$took"
printf 'state before the restore: %s\n' "$(drill state)"
lap 'work after the backup'

docker compose stop nats >/dev/null
volume 'find /data -mindepth 1 -delete && tar -C /data -xf /backup/jetstream.tar'
up nats
printf 'JetStream restored from the backup, losing every write after it\n'
lap 'restore'

printf 'hive heartbeat resumed: %s\n' "$(drill beat)"
printf 'agents died after the restore: %s\n' "$(drill die t2 t4)"
printf 'state after the first hub pass: %s\n' "$(drill pass)"
settle '"t2": {"ledger": "open"' '"t4": {"ledger": "open"'
lap 'reopen'
took="$(drill take 3)"
printf 'hive took the open and reopened tasks: %s\n' "$took"
printf 'done after the restore: %s\n' "$(drill done t2 t3 t4 t5 t6)"
task() {
  printf '"%s": {"ledger": "done", "claim": null, "launches": %s, "jetstream": [%s]}' "$1" "$2" "$3"
}
settle \
  '"t1": {"ledger": "done", "claim": null, "launches": 1,' \
  "$(task t2 2 '"exited", "exited"')" \
  "$(task t3 1 '"exited"')" \
  "$(task t4 2 '"exited", "exited"')" \
  "$(task t5 1 '"exited"')" \
  "$(task t6 1 '"exited"')" \
  '"agents": []' \
  '"unreported": []'
printf 'ledger against the recorded state after reconcile: %s\n' "$found"
lap 'final reconcile'

cleanup
left="$(docker ps --all --quiet --filter "$owned")$(docker volume ls --quiet --filter "$owned")"
left+="$(docker network ls --quiet --filter "$owned")"
if [[ -n "$left" ]]; then
  printf 'the stack left containers, volumes or networks behind: %s\n' "$left" >&2
  exit 1
fi
printf 'stack removed with its volumes and network\n'
lap 'teardown'
printf 'Recovery drill passed: after a JetStream restore the hub reconciled every task to done with none lost\n'
