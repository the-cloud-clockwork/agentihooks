"""Real tasks for the power cut's whole play.

Before the cut a hive that runs agents holds at least three tasks, admitted and launched through the swarm's real
code path: the real hub of the starters, a real `Spoke` and `LaneTasks` on the hive's eng lane, launching a
stand-in agent process with no model that a stand-in runtime starts and can find again. The swarm's record lives
on the played servers, like every other record of the night; its local ledger is a plain sqlite file beside the
play, untouched by the cut, because `LEDGER_DIR` names a folder outside the played servers.

A heartbeat publishes this hive's execution report with the pane ids of the agents the stand-in runtime still
finds alive, the shape the hub's reconciler reads to tell a dead agent's execution from a live one.

`python -m tests.chaos.tasks provision --url URL --swarm SLUG --repo REPO --count N` creates the swarm on the
records at URL and its local ledger with N ready tasks in the eng lane; prints their ids as a JSON list.

`python -m tests.chaos.tasks run --url URL --swarm SLUG --hive HIVE --journal PATH` serves the swarm's eng lane on
HIVE through a real Spoke and LaneTasks against the real hub at URL, journals every launch and reap, and beats the
hive's presence and execution report.
"""

import argparse
import json
import subprocess
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from scripts.swarm import capacity
from scripts.swarm.store import AgentRecord
from scripts.swarm_v2.runtime.base import Capability, Outcome, Recovery, SpawnRequest, Status
from tests.chaos.journal import Journal, now_ms

LANE = "eng"
TASK_COUNT = 3
PROVISION_S = 60.0
SEAT = capacity.Account("claude", "chaos-tasks", "OPEN", 0, None, 90, 8)
SLOT = {"harness": "claude", "account": "chaos-tasks", "kind": "subscription", "cap": 8}
POLL_MS = 500
BEAT_S = 15.0
QUIET = frozenset({"empty", "held"})
STAND_IN = (sys.executable, "-c", "import time; time.sleep(3600)")


def content(count: int) -> dict[str, Any]:
    """The seed content of a ledger with ``count`` ready tasks in the eng lane, no model profile needed."""
    return {
        "title": "chaos tasks",
        "overview": "stand-in tasks of the power cut's whole play",
        "phases": [{"title": "chaos", "description": "stand-in tasks with no model"}],
        "tasks": [
            {
                "title": f"chaos task {n}",
                "description": "a stand-in task with no model",
                "phase": "p1",
                "lane": LANE,
                "profile": "engineer",
            }
            for n in range(1, count + 1)
        ],
    }


def provision(url: str, slug: str, repo: Path, count: int = TASK_COUNT) -> list[str]:
    """Creates the swarm's record on the records at ``url`` and its local ledger with ``count`` ready tasks; the
    ids of the tasks the ledger holds, in the order it holds them."""
    from scripts.swarm.store import RedisStore, SwarmConfig
    from scripts.swarm_ledger import storage
    from tests.inbox import records_process

    store = RedisStore(records_process.client(url))
    store.create(SwarmConfig(slug, str(repo), count, count))
    store.update(slug, state="running", snapshot_minutes=0)
    repository = storage.default()
    repository.create(slug, content(count), size="swarm")
    return [task["id"] for task in repository.get_document(slug)["tasks"]]


def _lines(journal_path: Path) -> list[dict[str, Any]]:
    """The journal's lines that parsed whole; a line cut off by a kill mid write is left out."""
    found = []
    for line in journal_path.read_text().splitlines() if journal_path.exists() else []:
        try:
            said = json.loads(line)
        except ValueError:
            continue
        if isinstance(said, dict):
            found.append(said)
    return found


def _windows(lines: list[dict[str, Any]], task_ids: list[str]) -> dict[str, list[dict[str, Any]]]:
    """Every launch of each task as a window: its agent's name, when it launched and when it was reaped, None while
    it still runs; read from the journal's launched and reaped lines."""
    open_by_name: dict[str, dict[str, Any]] = {}
    windows: dict[str, list[dict[str, Any]]] = {task: [] for task in task_ids}
    for said in lines:
        name, task = said.get("name"), said.get("task")
        if not isinstance(name, str):
            continue
        if said.get("kind") == "launched" and task in windows:
            window = {"name": name, "launched_at": said["t"], "reaped_at": None}
            windows[task].append(window)
            open_by_name[name] = window
        elif said.get("kind") == "reaped":
            window = open_by_name.pop(name, None)
            if window is not None:
                window["reaped_at"] = said["t"]
    return windows


def _overlaps(found: list[dict[str, Any]]) -> bool:
    """Whether two windows of the same task held it at the same time."""
    ends = [window["reaped_at"] if window["reaped_at"] is not None else float("inf") for window in found]
    return any(
        found[a]["launched_at"] < ends[b] and found[b]["launched_at"] < ends[a]
        for a in range(len(found))
        for b in range(a + 1, len(found))
    )


def history(journal_path: Path, task_ids: list[str], cut_at_ms: int) -> dict[str, Any]:
    """The play report's tasks part: for every interrupted task its launch windows, how many of them are successors
    begun at or after the cut, whether no two of its windows overlap, and whether an agent still works on it."""
    windows = _windows(_lines(journal_path), task_ids)
    return {
        task: {
            "owners": found,
            "successors_after_the_cut": sum(1 for window in found if window["launched_at"] >= cut_at_ms),
            "one_owner_at_every_moment": not _overlaps(found),
            "working_at_the_end": bool(found) and found[-1]["reaped_at"] is None,
        }
        for task, found in windows.items()
    }


def misses(found: dict[str, Any]) -> list[str]:
    """Every way the tasks part of a report falls short of one successor for each interrupted task, none with two,
    none with zero, and one owner at every moment; empty when it shows it whole."""
    problems: list[str] = []
    for task, one in found.items():
        count = one["successors_after_the_cut"]
        if count != 1:
            problems.append(f"task {task} had {count} successors after the cut, not one")
        if not one["one_owner_at_every_moment"]:
            problems.append(f"task {task} had two owners holding it at the same time")
    return problems


class StandIn:
    """A real hive runtime with no model: ``spawn`` starts a process that does nothing, ``find`` and ``reap`` work
    on it for real, as a production runtime's would on the agent it placed."""

    backend = "chaos-tasks"
    capabilities: frozenset[Capability] = frozenset()

    def __init__(self, journal: Journal) -> None:
        self.journal = journal
        self._processes: dict[str, subprocess.Popen[bytes]] = {}
        self._tasks: dict[str, str] = {}

    def pane_ids(self) -> list[str]:
        """The pane ids of every agent this runtime still finds alive, for the hive's execution report."""
        return [f"stand-in:{name}" for name, process in self._processes.items() if process.poll() is None]

    def spawn(self, request: SpawnRequest) -> Outcome:
        fence = request.task["claim_fence"]
        fields = {"task": request.task["id"], "claim": fence["key"], "revision": fence["revision"]}
        process = subprocess.Popen(STAND_IN)
        self._processes[request.name] = process
        self._tasks[request.name] = request.task["id"]
        self.journal.write("launched", name=request.name, **fields)
        placed = SimpleNamespace(
            pane_id=f"stand-in:{request.name}", harness="chaos", account=SEAT.name, launched_at=now_ms()
        )
        return Outcome("spawn", Status.OK, self.backend, value=placed)

    def find(self, name: str) -> Outcome:
        process = self._processes.get(name)
        alive = process is not None and process.poll() is None
        return Outcome("find", Status.OK, self.backend, value=name if alive else None)

    def reap(self, name: str) -> Outcome:
        process = self._processes.pop(name, None)
        task = self._tasks.pop(name, "")
        if process is not None:
            if process.poll() is None:
                process.kill()
            process.wait(30)
            self.journal.write("reaped", name=name, task=task)
        return Outcome("reap", Status.OK, self.backend)

    def observe(self, agent: AgentRecord) -> Outcome:
        return Outcome("observe", Status.UNSUPPORTED, self.backend, detail="a stand-in runtime observes nothing")

    def command(self, agent: AgentRecord, text: str) -> Outcome:
        return Outcome("command", Status.UNSUPPORTED, self.backend, detail="a stand-in runtime takes no command")

    def drain(self, agent: AgentRecord) -> Outcome:
        return Outcome("drain", Status.UNSUPPORTED, self.backend, detail="a stand-in runtime drains nothing")

    def terminate(self, agent: AgentRecord, homes: tuple = ()) -> Outcome:
        return self.reap(agent.name)

    def recover(self, agent: AgentRecord, mode: Recovery, config: Any, text: str) -> Outcome:
        return Outcome("recover", Status.UNSUPPORTED, self.backend, detail="a stand-in runtime recovers nothing")


def _accounts(*_args: Any, **_kwargs: Any) -> list[capacity.Account]:
    return [SEAT]


def _beat_presence(bus: Any, slug: str, hive: str, stopping: threading.Event) -> None:
    from scripts.hive import presence

    while not stopping.is_set():
        try:
            presence.beat(bus.for_swarm(slug), hive, presence.now_ms())
        except Exception as exc:
            print(f"chaos tasks: presence beat failed ({type(exc).__name__}: {exc})", file=sys.stderr)
        stopping.wait(BEAT_S)


def _beat_report(store: Any, hive: str, runtime: StandIn, stopping: threading.Event) -> None:
    from scripts.hive import reports

    key = reports.key(hive)
    while not stopping.is_set():
        try:
            report = {"observed_at": now_ms(), "executions": {}, "pane_ids": runtime.pane_ids()}
            store.redis.set(key, json.dumps(report), ex=int(BEAT_S * 4))
        except Exception as exc:
            print(f"chaos tasks: execution report failed ({type(exc).__name__}: {exc})", file=sys.stderr)
        stopping.wait(BEAT_S)


def _beat_seat(store: Any, hive: str, runtime: StandIn, stopping: threading.Event) -> None:
    """Tells the hub this hive's one account seat as a real hive's heartbeat does: the hive's record with its slots,
    and beside it the sessions it runs and a fresh reading of the seat's quota. The hub's admission reads accounts
    from nowhere else, and with none it refuses every launch."""
    from scripts.hive import hive_state, registry

    key, seat = registry.key(hive), f"{SLOT['harness']}:{SLOT['account']}"
    while not stopping.is_set():
        try:
            now = now_ms()
            hive_state.indexed(store.redis, hive, True)
            registry.beat(store.redis, hive, {"heartbeat_at": now, "slots": [SLOT]})
            unused = {"used": 0, "resets_at": now // 1000 + 86_400}
            quota = {seat: {"five_hour": unused, "seven_day": unused, "observed_at": now / 1000}}
            store.redis.set(f"{key}:sessions", json.dumps({seat: len(runtime.pane_ids())}), ex=int(BEAT_S * 4))
            store.redis.set(f"{key}:quota", json.dumps(quota), ex=int(BEAT_S * 4))
        except Exception as exc:
            print(f"chaos tasks: seat beat failed ({type(exc).__name__}: {exc})", file=sys.stderr)
        stopping.wait(BEAT_S)


def serve(url: str, slug: str, hive: str, journal_path: Path) -> None:
    """Serves the swarm's eng lane on ``hive`` through a real Spoke and LaneTasks against the real hub at ``url``,
    until ended; never returns on its own. Waits out a store or bus not open yet instead of exiting, as a real
    hive's own daemon does."""
    from scripts.events.config import BusConfig
    from scripts.events.factory import open_bus
    from scripts.hive.lanes import LaneTasks
    from scripts.hive.spoke import Spoke, SpokeConfig
    from scripts.swarm.store import connect

    journal = Journal(journal_path, hive)
    bus: Any = None
    while bus is None:
        try:
            bus = open_bus(BusConfig(backend="nats", url=url, provision=False))
        except Exception as exc:
            journal.write("waiting", error=f"{type(exc).__name__}: {exc}")
            time.sleep(1.0)
    store: Any = None
    config: Any = None
    while config is None:
        try:
            store = store or connect()
            config = store.config(slug)
        except Exception as exc:
            journal.write("waiting", error=f"{type(exc).__name__}: {exc}")
            time.sleep(1.0)
    runtime = StandIn(journal)
    spoke_config = SpokeConfig(config, LANE, hive, accounts=_accounts)
    tasks = LaneTasks(bus, hive, store.config)
    spoke = Spoke(spoke_config, bus, runtime, tasks)
    stopping = threading.Event()
    beats = [
        threading.Thread(target=_beat_presence, args=(bus, slug, hive, stopping), daemon=True),
        threading.Thread(target=_beat_report, args=(store, hive, runtime, stopping), daemon=True),
        threading.Thread(target=_beat_seat, args=(store, hive, runtime, stopping), daemon=True),
    ]
    for beat in beats:
        beat.start()
    journal.write("connected")
    try:
        previous, polls = None, 0
        while True:
            outcome = spoke.poll(POLL_MS)
            polls += 1
            if outcome not in QUIET and (outcome != previous or outcome == "started"):
                journal.write("poll", outcome=outcome)
            elif polls % 40 == 0:
                journal.write("poll", outcome=outcome, every=40)
            previous = outcome
            if outcome not in QUIET | {"started"}:
                time.sleep(0.5)
    finally:
        stopping.set()


def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser(prog="chaos tasks")
    sub = parser.add_subparsers(dest="command", required=True)

    provisioning = sub.add_parser("provision")
    provisioning.add_argument("--url", required=True)
    provisioning.add_argument("--swarm", required=True)
    provisioning.add_argument("--repo", type=Path, required=True)
    provisioning.add_argument("--count", type=int, default=TASK_COUNT)

    running = sub.add_parser("run")
    running.add_argument("--url", required=True)
    running.add_argument("--swarm", required=True)
    running.add_argument("--hive", required=True)
    running.add_argument("--journal", required=True)

    args = parser.parse_args(argv)
    if args.command == "provision":
        args.repo.mkdir(parents=True, exist_ok=True)
        print(json.dumps(provision(args.url, args.swarm, args.repo, args.count)))
        return 0
    serve(args.url, args.swarm, args.hive, Path(args.journal))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
