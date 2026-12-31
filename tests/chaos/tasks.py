"""Real tasks for the power cut's whole play.

Before the cut a hive that runs agents holds at least three tasks, admitted and launched through the swarm's real
code path: the real hub of the starters, a real `Spoke` and `LaneTasks` on the hive's eng lane, launching a
stand-in agent process with no model that a stand-in runtime starts and can find again. The swarm's record lives
on the played servers; its local ledger is a sqlite file beside the play, in the folder `LEDGER_DIR` names.

The cut ends the hive and every agent with it, as a power loss ends every process of a machine. The hive that
starts again reports as a real one does on a new pod: no agent, no pane, and a start later than every launch before
it. The hub then orders it to reopen the conversation of each agent that recorded one, which the real order
consumer of a hive answers here through the stand-in runtime, and hands the task of the one agent that recorded
none to a fresh agent.

`python -m tests.chaos.tasks provision --url URL --swarm SLUG --repo REPO --count N` creates the swarm on the
records at URL and its local ledger with N ready tasks in the eng lane; prints their ids as a JSON list.

`python -m tests.chaos.tasks run --url URL --swarm SLUG --hive HIVE --journal PATH --fresh TASK` serves the eng lane
on HIVE against the real hub at URL, journals every launch and reap, beats the hive's presence, seat and execution
report and answers the hub's orders; the agent of TASK records no conversation.
"""

import argparse
import json
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from scripts.hive.orders import RESUME_DEADLINE_MS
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
AGENTS_S = 60.0
QUIET = frozenset({"empty", "held"})
STAND_IN = (sys.executable, "-c", "import time; time.sleep(3600)")
ROOM = {"cpus": 16, "load5": 0.0}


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


def _windows(lines: list[dict[str, Any]], task_ids: list[str], cut_at_ms: int) -> dict[str, list[dict[str, Any]]]:
    """Every launch of each task as a window: its agent's name, when it launched and when it ended, None while it
    still runs, whether it reopened a conversation and whether it recorded one; read from the journal's launched and
    reaped lines. A window open at the cut ended there, with every process of the hive."""
    open_by_name: dict[str, dict[str, Any]] = {}
    windows: dict[str, list[dict[str, Any]]] = {task: [] for task in task_ids}
    for said in lines:
        name, task = said.get("name"), said.get("task")
        if not isinstance(name, str):
            continue
        if said.get("kind") == "launched" and task in windows:
            window = {
                "name": name,
                "launched_at": said["t"],
                "reaped_at": None,
                "ended_by_the_cut": False,
                "resumed": bool(said.get("resumed")),
                "conversation": bool(said.get("conversation")),
            }
            windows[task].append(window)
            open_by_name[name] = window
        elif said.get("kind") == "reaped":
            window = open_by_name.pop(name, None)
            if window is not None:
                window["reaped_at"] = said["t"]
    for found in windows.values():
        for window in found:
            if window["launched_at"] < cut_at_ms and (window["reaped_at"] is None or window["reaped_at"] > cut_at_ms):
                window["reaped_at"], window["ended_by_the_cut"] = cut_at_ms, True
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
    """The play report's tasks part: for every task its launch windows, whether the cut ended an agent that held it,
    how many of its windows are successors begun at or after the cut, whether no two of its windows overlap, whether
    an agent still works on it, and whether an agent that had recorded a conversation got it back."""
    windows = _windows(_lines(journal_path), task_ids, cut_at_ms)
    told: dict[str, Any] = {}
    for task, found in windows.items():
        before = [window for window in found if window["ended_by_the_cut"]]
        after = [window for window in found if window["launched_at"] >= cut_at_ms]
        told[task] = {
            "owners": found,
            "interrupted": bool(before),
            "successors_after_the_cut": len(after),
            "one_owner_at_every_moment": not _overlaps(found),
            "working_at_the_end": bool(found) and found[-1]["reaped_at"] is None,
            "had_a_conversation": any(window["conversation"] for window in before),
            "resumed": any(window["resumed"] for window in after),
        }
    return told


def way(one: dict[str, Any]) -> str:
    """How a task came through the cut, in the words the gate's report keeps of each play."""
    if not one["interrupted"]:
        return "held by no agent at the cut"
    count = one["successors_after_the_cut"]
    if count != 1 or not one["one_owner_at_every_moment"] or not one["working_at_the_end"]:
        return f"{count} successors, one owner at every moment: {one['one_owner_at_every_moment']}"
    return "resumed by its own agent" if one["resumed"] else "taken by a fresh agent"


def misses(found: dict[str, Any], back_after_s: float | None = None, aim_s: float | None = None) -> list[str]:
    """Every way the tasks part of a report falls short: each task held by an agent the cut ended, one successor for
    it, none with two, none with zero, one owner at every moment, that successor still at work, a conversation
    reopened where one was recorded, and the wait for an unanswered resume order, on top of the play's own seconds,
    within the aim; empty when it shows all of it."""
    problems: list[str] = []
    for task, one in found.items():
        count = one["successors_after_the_cut"]
        if not one["interrupted"]:
            problems.append(f"task {task} was held by no agent when the power was cut")
        if count != 1:
            problems.append(f"task {task} had {count} successors after the cut, not one")
        if not one["one_owner_at_every_moment"]:
            problems.append(f"task {task} had two owners holding it at the same time")
        if count and not one["working_at_the_end"]:
            problems.append(f"task {task} has no agent at work at the end of the play")
        if count and one["had_a_conversation"] != one["resumed"]:
            way = "replaced by a fresh agent" if one["had_a_conversation"] else "resumed"
            problems.append(f"task {task} was {way}, against what its agent had recorded of a conversation")
    wait_s = RESUME_DEADLINE_MS / 1000
    if found and back_after_s is not None and aim_s is not None and back_after_s + wait_s > aim_s:
        problems.append(
            f"the agents were at work {back_after_s} s after the servers started; with the {wait_s:g} s the hub waits"
            f" for a resume order nobody answers that is past the aim of {aim_s:g} s"
        )
    return problems


class StandIn:
    """A real hive runtime with no model: ``spawn`` and ``recover`` start a process that does nothing, ``find`` and
    ``reap`` work on it for real, as a production runtime's would on the agent it placed. The agent of a task in
    ``fresh`` records no conversation, so nothing of it can be reopened."""

    backend = "chaos-tasks"
    capabilities: frozenset[Capability] = frozenset()

    def __init__(
        self,
        journal: Journal,
        fresh: frozenset[str] = frozenset(),
        joined: Callable[[str, str, str, int], None] = lambda *_: None,
    ) -> None:
        self.journal, self.fresh, self.joined = journal, fresh, joined
        self._lock = threading.Lock()
        self._processes: dict[str, subprocess.Popen[bytes]] = {}
        self._tasks: dict[str, str] = {}
        self._executions: dict[str, tuple[str, int]] = {}
        self._panes: dict[str, str] = {}

    def names(self) -> list[str]:
        """The names of the agents this runtime still finds alive."""
        with self._lock:
            return sorted(name for name, process in self._processes.items() if process.poll() is None)

    def panes(self) -> list[str]:
        """The panes of the agents this runtime still finds alive."""
        live = set(self.names())
        with self._lock:
            return sorted(pane for name, pane in self._panes.items() if name in live)

    def admitted(self) -> dict[str, dict[str, Any]]:
        """Each live agent's execution as a hive reports those the hub admitted: its generation and a working pane."""
        live = set(self.names())
        with self._lock:
            return {
                execution: {"generation": generation, "pane": {"state": "working"}, "binding": None}
                for name, (execution, generation) in self._executions.items()
                if name in live
            }

    def _start(self, name: str, task: str, execution: str, generation: int, **said: Any) -> tuple[str, int]:
        """Start the process of an agent in a pane of its own; that pane and when it started."""
        with self._lock:
            process, launched = subprocess.Popen(STAND_IN), now_ms()
            self._processes[name], self._tasks[name] = process, task
            self._executions[name] = (execution, generation)
            self._panes[name] = f"stand-in:{name}:{launched}"
            self.journal.write("launched", name=name, task=task, pid=process.pid, **said)
        return self._panes[name], launched

    def spawn(self, request: SpawnRequest) -> Outcome:
        task, fence = request.task, request.task["claim_fence"]
        conversation = "" if task["id"] in self.fresh else f"conversation-{request.name}"
        pane, launched = self._start(
            request.name,
            task["id"],
            task["execution_id"],
            task["execution_generation"],
            claim=fence["key"],
            revision=fence["revision"],
            conversation=bool(conversation),
        )
        self.joined(request.name, task["id"], task["execution_id"], task["execution_generation"])
        placed = SimpleNamespace(
            pane_id=pane, harness="chaos", account=SEAT.name, launched_at=launched, conversation_id=conversation
        )
        return Outcome("spawn", Status.OK, self.backend, value=placed)

    def find(self, name: str) -> Outcome:
        return Outcome("find", Status.OK, self.backend, value=name if name in self.names() else None)

    def reap(self, name: str) -> Outcome:
        with self._lock:
            process = self._processes.pop(name, None)
            task = self._tasks.pop(name, "")
            self._executions.pop(name, None)
            self._panes.pop(name, None)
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
        """Reopen the agent's conversation as a hive does: a new process under its name, in a pane of its own."""
        pane, launched = self._start(agent.name, agent.task, agent.execution_id, agent.generation, resumed=True)
        placed = SimpleNamespace(
            pane_id=pane, harness=agent.harness, account=agent.account, launched_at=launched, profile_decision={}
        )
        return Outcome("recover", Status.OK, self.backend, value=placed)


def _joins(store: Any, slug: str, hive: str) -> Callable[[str, str, str, int], None]:
    """Files for a started agent the join report its session files on a real hive, every check passed: without one
    the hub's launch check takes the launch for failed and orders the agent stopped a minute after its start."""
    from scripts.hive import join_report

    checks = dict.fromkeys((*join_report.REQUIRED, *join_report.OPTIONAL), True)

    def file(name: str, task: str, execution: str, generation: int) -> None:
        agent = AgentRecord(name, LANE, task, hive=hive, execution_id=execution, generation=generation)
        try:
            join_report.start(store.redis, slug, agent, f"session-{name}", checks, {}, now_ms())
        except Exception as exc:
            print(f"chaos tasks: join report of {name} failed ({type(exc).__name__}: {exc})", file=sys.stderr)

    return file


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


def _beat_report(store: Any, hive: str, runtime: StandIn, started_at: int, stopping: threading.Event) -> None:
    """Tells the hub what this hive runs as a real hive's heartbeat does: the names and panes of its agents, their
    executions with a working pane as for agents the hub admitted, and when this hive started, which stands for the
    start of its pod. The panes are listed as a hive that also hosts placed agents lists them, because the hub takes
    an agent it admitted as ended at once only by a pane that is gone; a report that merely names it no longer counts
    after the six minutes a starting agent is given, longer than a play."""
    from scripts.hive import parts, reports

    key = reports.key(hive)
    while not stopping.is_set():
        try:
            report = {
                "names": runtime.names(),
                "panes": {},
                "pane_ids": runtime.panes(),
                "executions": {},
                "admitted": runtime.admitted(),
                "observed_at": now_ms(),
                "started_at": started_at,
            }
            whole = parts.joined(store.redis, hive, key, report, reports.joined)
            store.redis.set(key, json.dumps(whole), ex=int(BEAT_S * 4))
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
            store.redis.set(f"{key}:sessions", json.dumps({seat: len(runtime.names())}), ex=int(BEAT_S * 4))
            store.redis.set(f"{key}:quota", json.dumps(quota), ex=int(BEAT_S * 4))
        except Exception as exc:
            print(f"chaos tasks: seat beat failed ({type(exc).__name__}: {exc})", file=sys.stderr)
        stopping.wait(BEAT_S)


def _beat_orders(store: Any, hive: str, runtime: StandIn, stopping: threading.Event) -> None:
    """Answers the hub's orders to this hive once a heartbeat with a real hive's own consumer; a resume order runs
    here, in the beat, where a real hive starts a process for it."""
    from scripts.hive.orders import Consumer

    held: Any = runtime
    consumer = Consumer(store.redis, hive, held)
    consumer.offbeat = consumer.run_resume
    while not stopping.is_set():
        try:
            consumer.poll_commands()
        except Exception as exc:
            print(f"chaos tasks: orders failed ({type(exc).__name__}: {exc})", file=sys.stderr)
        stopping.wait(BEAT_S)


def serve(url: str, slug: str, hive: str, journal_path: Path, fresh: frozenset[str] = frozenset()) -> None:
    """Serves the swarm's eng lane on ``hive`` through a real Spoke and LaneTasks against the real hub at ``url``,
    until ended; never returns on its own. Waits out a store or bus not open yet instead of exiting, as a real
    hive's own daemon does."""
    from scripts.events.config import BusConfig
    from scripts.events.factory import open_bus
    from scripts.hive.lanes import LaneTasks
    from scripts.hive.spoke import Spoke, SpokeConfig
    from scripts.swarm.store import connect

    started_at = now_ms()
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
    runtime = StandIn(journal, fresh, _joins(store, slug, hive))
    spoke_config = SpokeConfig(config, LANE, hive, accounts=_accounts)
    tasks = LaneTasks(bus, hive, store.config)
    spoke = Spoke(spoke_config, bus, runtime, tasks, measure=lambda: dict(ROOM))
    stopping = threading.Event()
    beats = [
        threading.Thread(target=_beat_presence, args=(bus, slug, hive, stopping), daemon=True),
        threading.Thread(target=_beat_report, args=(store, hive, runtime, started_at, stopping), daemon=True),
        threading.Thread(target=_beat_seat, args=(store, hive, runtime, stopping), daemon=True),
        threading.Thread(target=_beat_orders, args=(store, hive, runtime, stopping), daemon=True),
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
    running.add_argument("--fresh", action="append", default=[])

    args = parser.parse_args(argv)
    if args.command == "provision":
        args.repo.mkdir(parents=True, exist_ok=True)
        print(json.dumps(provision(args.url, args.swarm, args.repo, args.count)))
        return 0
    serve(args.url, args.swarm, args.hive, Path(args.journal), frozenset(args.fresh))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
