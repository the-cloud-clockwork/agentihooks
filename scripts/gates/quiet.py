"""The quiet claim gate: a worker holding a claim with no progress signal for 30 minutes must say what it is doing.

The tick raises the flag on the agent's shared progress mark. The hive that runs the agent, or the tick for an agent of
its own machine, copies it to the verdict file gates/quiet/<agent>, which a bash shim tests on every tool call. While it
stands every call is refused except the ledger, swarm and msg commands, until `swarm <slug> progress` clears it. In log
only mode, the default, the call is recorded and let through. A copy nobody renews lapses, so a machine that cannot
reach the store refuses nothing.
"""

import json
import math
import sys
import time
from collections.abc import Iterable
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from scripts.gates import intent_carry, log
from scripts.gates.base import Call, Decision, Who
from scripts.gates.identity import _pinned_args, simple_commands
from scripts.gates.progress import Progress
from scripts.gates.verdicts import Verdicts
from scripts.swarm_ledger import ledger_workspace

NAME = "quiet"
QUIET_MINUTES = 30
MINUTE_MS = 60_000
COPY_LASTS_MS = 3 * MINUTE_MS
RAISED = "quiet-raised"
RAISED_KEPT_MS = 7 * 24 * 60 * MINUTE_MS
STATUS = "status line"
WORKERS = frozenset({"eng", "ci", "review"})
HELD = frozenset({"claimed", "pr"})
GONE = frozenset({"finished", "awaiting-decision"})


def written_at(slug, task_id):
    try:
        return int((ledger_workspace.folder(slug, task_id) / "progress.md").stat().st_mtime * 1000)
    except (OSError, ValueError):
        return 0


def last_signals(redis: Any, slug: str, agents: list[Any]) -> dict[str, int]:
    """Latest progress signal of each agent: its outcome, progress line, start, launch or the end of its last wait. The
    line of an agent on another hive has the time that hive read, because the copy of the file here is rewritten on
    every status publish."""
    from scripts.hive import reports
    from scripts.swarm import idle

    names = [agent.name for agent in agents]
    marks, waited = Progress(redis, slug).read_each(names), idle.waited_each(redis, slug, names)
    return {
        agent.name: max(
            marks[agent.name].outcome_at,
            marks[agent.name].wrote_at if reports.workspace_host(agent) else written_at(slug, agent.task),
            agent.started_at,
            agent.launched_at,
            waited[agent.name],
        )
        for agent in agents
    }


def declared_wait(redis: Any, slug: str, name: str, now_ms: int) -> bool:
    from scripts.swarm import idle

    return declared(idle.wait(redis, slug, name), now_ms)


def declared(held: dict[str, Any] | None, now_ms: int) -> bool:
    """Whether a stored wait names what it waits on and has not ended."""
    from scripts.swarm import idle

    return bool(held and held["until"] > now_ms and idle.named(held))


def holding(agent, rows):
    task = rows.get(agent.task, {})
    return (
        agent.lane in WORKERS
        and agent.state not in GONE
        and task.get("state") in HELD
        and task.get("claimed_by") == agent.name
    )


def quiet_since(redis: Any, slug: str, agents: Iterable[Any], rows: dict[str, Any], now_ms: int) -> dict[str, int]:
    """Last progress signal of each worker holding its claim; a declared wait is never quiet and its end restarts the
    clock, and an agent with no signal at all, not even a start time, is not measured."""
    from scripts.swarm import idle

    holders = [agent for agent in agents if holding(agent, rows)]
    waits = idle.waits(redis, slug, [agent.name for agent in holders])
    signals = last_signals(redis, slug, [agent for agent in holders if not declared(waits[agent.name], now_ms)])
    return {name: signal for name, signal in signals.items() if signal}


def quiet_minutes(redis: Any, slug: str, agents: Iterable[Any], rows: dict[str, Any], now_ms: int) -> dict[str, int]:
    """Minutes each worker holding its claim has gone without a progress signal, measured from ``quiet_since``."""
    return {
        name: (now_ms - signal) // MINUTE_MS for name, signal in quiet_since(redis, slug, agents, rows, now_ms).items()
    }


def refusal(slug, task_id, minutes):
    return (
        f"quiet for {minutes} minutes on task {task_id}: run agentihooks swarm {slug} progress --doing <what> "
        "--ends-when <what> to say what you are doing and when it ends"
    )


def _flagged(slug, home):
    folder = log.gates_dir(slug, home) / NAME
    return {path.name for path in folder.iterdir() if not path.name.startswith(".")} if folder.is_dir() else set()


def lift(redis: Any, slug: str, name: str, home: Path | None = None) -> None:
    """Take a standing flag off the agent's shared mark and off this machine, with no wait for a pass or a beat."""
    Progress(redis, slug).unflag(name)
    Verdicts(slug, NAME, home).clear(name)


def deliver(redis: Any, slug: str, tasks: dict[str, str], now_ms: int, home: Path | None = None) -> None:
    """Bring the shared marks and this machine in line for the agents it runs, each named with its task: the time of
    its progress line goes to its mark, its flag and its intent verdicts come to the files its gates read. A copy with
    no flag goes, and one of an agent this caller does not run is left to lapse, since the tick and a hive can share a
    home."""
    marks, flags = Progress(redis, slug), Verdicts(slug, NAME, home)
    for name, mark in marks.read_each(sorted({*tasks, *_flagged(slug, home)})).items():
        wrote = written_at(slug, tasks[name]) if name in tasks else 0
        if wrote > mark.wrote_at:
            marks.wrote(name, wrote)
        if not mark.quiet:
            flags.clear(name)
        elif name in tasks:
            flags.write(name, NAME, mark.quiet, mark.quiet_at, seen=now_ms)
        if name in tasks:
            intent_carry.keep(slug, name, tasks[name], mark.intent, now_ms, home)


def _keep(store: Any, slug: str, row: log.Row) -> None:
    keep_line(store, slug, RAISED, row)


def keep_line(store: Any, slug: str, name: str, row: log.Row) -> None:
    """Keep a gate log line for seven days under ``name`` in the swarm's store, since the gate log goes with the pod
    that ran the tick. A store that refuses costs only this line."""
    from scripts.storage.errors import StoreError

    try:
        with store.redis.pipeline() as pipe:
            queue_lines(pipe, store.key(slug, name), [row])
            pipe.execute()
    except StoreError as exc:
        print(f"{row.gate} flag line of {row.agent} not kept in the store of {slug} ({exc})", file=sys.stderr)


def queue_lines(pipe: Any, key: str, rows: list[log.Row]) -> None:
    """Queue the gate log lines ``rows``, at least one and the newest last, on ``pipe`` to be kept for seven days."""
    pipe.zadd(key, {json.dumps(asdict(row)): row.at for row in rows})
    pipe.zremrangebyscore(key, -math.inf, f"({rows[-1].at - RAISED_KEPT_MS}")
    pipe.pexpire(key, RAISED_KEPT_MS)


def kept_lines(store: Any, slug: str, name: str, since_ms: int) -> list[dict[str, Any]]:
    """The lines kept under ``name`` since then, oldest first, whichever controller wrote them."""
    return [json.loads(line) for line in store.redis.zrangebyscore(store.key(slug, name), since_ms, math.inf)]


def raised(store: Any, slug: str, since_ms: int) -> list[dict[str, Any]]:
    """The gate log line of each quiet flag raised since then."""
    return kept_lines(store, slug, RAISED, since_ms)


def flags_command(store: Any, args: Any) -> None:
    """Print the quiet flags raised in the last ``--hours`` as one JSON document."""
    since = int(time.time() * 1000 - args.hours * 60 * MINUTE_MS)
    print(json.dumps({"since": since, "raised": raised(store, args.slug, since)}))


def quiet_pass(store: Any, slug: str, rows: dict[str, Any], now_ms: int, home: Path | None = None) -> list[str]:
    """Raise the flag of each agent quiet for ``QUIET_MINUTES`` and clear the others, on the shared marks, then copy
    those of the agents this machine runs. Steady tool calls count here only: the health findings that read
    ``quiet_minutes`` look for a claim with no outcome, busy or not. The waits are read again before a flag is raised,
    so one declared since the pass began holds."""
    from scripts.hive import reports
    from scripts.swarm import idle

    agents: dict[str, Any] = {agent.name: agent for agent in store.agents(slug)}
    marks, actions = Progress(store.redis, slug), list[str]()
    held = marks.read_each(sorted(agents))
    quiet = {
        name: min(minutes, (now_ms - held[name].worked_at) // MINUTE_MS)
        for name, minutes in quiet_minutes(store.redis, slug, agents.values(), rows, now_ms).items()
    }
    standing = {name for name, minutes in quiet.items() if minutes >= QUIET_MINUTES}
    flagged = {name for name, mark in held.items() if mark.quiet}
    raising = sorted(standing - flagged)
    waits = idle.waits(store.redis, slug, raising)
    for name in raising:
        if declared(waits[name], now_ms):
            continue
        agent, minutes = agents[name], quiet[name]
        reason = refusal(slug, agent.task, minutes)
        marks.flag(name, reason, now_ms)
        row = log.Row.of(NAME, "count", Who(name=name, task=agent.task), reason=reason, now_ms=now_ms)
        log.append(slug, row, home)
        _keep(store, slug, row)
        actions.append(f"raised the quiet flag on {name}: {minutes} minutes with no progress on task {agent.task}")
    for name in sorted(flagged - standing):
        marks.unflag(name)
        actions.append(f"cleared the quiet flag on {name}")
    here = {name: agent.task for name, agent in agents.items() if not reports.workspace_host(agent)}
    deliver(store.redis, slug, here, now_ms, home)
    return actions


@dataclass(frozen=True)
class Status:
    doing: str
    ends_when: str

    @property
    def line(self):
        return f"Doing {self.doing}. Done when {self.ends_when}."


def report(
    store: Any, ledger: Any, slug: str, agent: Any, status: Status, now_ms: int, home: Path | None = None
) -> str:
    """Put what the agent says it does on its task and in its progress file, as an outcome that clears its flag."""
    line = status.line
    Progress(store.redis, slug).outcome(agent.name, STATUS, now_ms)
    lift(store.redis, slug, agent.name, home)
    ledger.comment(slug, agent.task, line, agent.name)
    path = ledger_workspace.folder(slug, agent.task) / "progress.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("ab") as out:
        out.write(f"{datetime.fromtimestamp(now_ms / 1000, timezone.utc).isoformat()} {line}\n".encode())
    return line


def allowed(call: Call) -> bool:
    commands = simple_commands(call.command) if call.tool == "Bash" else []
    return bool(commands) and all(_pinned_args(words) is not None for words in commands)


class QuietClaim:
    name = NAME
    default_mode = "observe"

    def matches(self, call):
        return bool(call.tool)

    def decide(self, call: Call, who: Who, state: Verdicts) -> Decision:
        """Refuse the call of an agent whose flag was copied here lately, unless it is a command that answers it."""
        if not who.pinned:
            return Decision()
        flag = state.read(who.name)
        if flag is None or allowed(call) or time.time() * 1000 - flag["seen"] > COPY_LASTS_MS:
            return Decision()
        return Decision.deny(flag["reason"])
