"""A worker whose wait cannot end soon hands its task over and frees its place; a successor starts when the wait ends.

A wait for a time more than thirty minutes away, on another task, or a bare wait of more than thirty minutes is long
from its start. Any other wait is long once it passes one hour, counted over waits declared again on the same thing,
but a wait on checks or a lab check never is. While the draft pull request of the agent's task is open and green, a
time more than ten minutes away is long from the start and any other wait once it passes ten minutes. The long-wait
gate picks the mode in the swarm config: enforce, the default, hangs the agent's task on a waiting task in the slave
lane, which no worker claims, and asks the agent to park with its handoff. The agent keeps its place until that document
arrives. observe logs each long wait once and touches nothing else. The waiting task is closed when the wait ends, in
every mode, so no parked task stays held.
"""

import json
import sys
from dataclasses import dataclass
from typing import Any

from scripts.gates import Who, modes, quiet
from scripts.gates import log as gate_log
from scripts.inbox import record_step
from scripts.swarm import agent_reads, done_gate, hash_pages, hold_expiry, idle, install_wait, waits
from scripts.swarm.store import HISTORY_KEPT, AgentRecord

MINUTE_MS = 60_000
START_MS = 30 * MINUTE_MS
PASSED_MS = 60 * MINUTE_MS
DRAFT_MS = 10 * MINUTE_MS
GAP_MS = 10 * MINUTE_MS
OPEN = "long-waits"
SEEN = "long-waits-seen"
LOGGED = "long-waits-logged"
KEPT = ("checks", "lab")
LANE = "slave"
SENDER = "swarm"
CLOSABLE = ("open", "claimed", "blocked")
NOT_DUPLICATE = "each long wait holds its own parked task"
TEXT = (
    "Your wait on task {task} is long: {reason}. The swarm hung the task on the waiting task {waiting}, which it closes "
    "when the wait ends, and a successor then starts from your document. If the task has other work you can do now, do "
    "that work first. When you wait for somebody's word, ask for it with agentihooks msg send and declare agentihooks "
    "swarm {slug} wait --on reply <id>, so the answer starts the successor. Once only the wait is left, commit and push "
    "your branch, write a Handoff v2 with the handoff skill, run agentihooks swarm {slug} park <doc> and stop. When "
    "park refuses because the task records no branch, run agentihooks swarm {slug} handoff <doc> --reason exit instead. You "
    "keep your place until the document arrives. When the wait already ended, go on with the task and close this "
    "message with agentihooks msg close and its id, done."
)


@dataclass(frozen=True)
class LongWaitGate:
    name: str = "long-wait"
    default_mode: str = "enforce"


GATE = LongWaitGate()


@dataclass(frozen=True)
class Pass:
    """What one pass over the long waits reads and writes."""

    store: Any
    slug: str
    ledger: Any
    reads: waits.Reads
    now_ms: int
    agents: list[AgentRecord]
    gates: dict[str, Any]

    def key(self, name: str) -> str:
        return str(self.store.key(self.slug, name))


@dataclass(frozen=True)
class Seen:
    """When the long waits seen before began, by the agents asked about, and how many the store keeps in all."""

    starts: dict[str, str]
    count: int


def _thing(held: dict[str, Any]) -> tuple[str, str]:
    on: dict[str, str] = held.get("on") or {}
    return on.get("kind", ""), on.get("target", "")


def since(history: list[dict[str, Any]], held: dict[str, Any]) -> int:
    """When the agent began to wait on the thing of ``held``, over waits declared again within ten minutes."""
    start = int(held["at"])
    for earlier in reversed(history):
        if earlier["at"] >= start:
            continue
        if _thing(earlier) != _thing(held) or start - earlier["until"] > GAP_MS:
            break
        start = int(earlier["at"])
    return start


def why(held: dict[str, Any], start: int, now_ms: int, draft: bool = False) -> str:
    """Why the wait ``held``, begun at ``start``, frees its agent's place, or '' while the agent keeps it; ``draft``
    judges it by the marks beside a green draft."""
    kind, target = _thing(held)
    if kind in KEPT:
        return ""
    if kind == "task":
        return f"it waits on task {target}"
    if kind == "time" and (waits.time_ms(target) or 0) - held["at"] > (DRAFT_MS if draft else START_MS):
        return f"it waits until {target}"
    planned = held["until"] - held["at"]
    if not kind and planned > START_MS:
        return f"it waits {planned // MINUTE_MS} minutes for {held['reason'] or 'something it did not name'}"
    if now_ms - start > (DRAFT_MS if draft else PASSED_MS):
        return (
            f"it has waited {(now_ms - start) // MINUTE_MS} minutes on {f'{kind} {target}'.strip() or held['reason']}"
        )
    return ""


def _kept_ms(history: list[dict[str, Any]], since_ms: int, until_ms: int) -> int:
    """How long the waits of ``history`` held their agent past the mark of a long wait between the two times."""
    total = 0
    for held in history:
        if _thing(held)[0] in KEPT:
            continue
        mark = held["at"] if why(held, held["at"], held["at"]) else since(history, held) + PASSED_MS
        total += max(0, min(held["until"], until_ms) - max(mark, held["at"], since_ms))
    return total


def hours(store: Any, slug: str, since_ms: int, until_ms: int) -> float | None:
    """The hours the workers of the swarm kept their place past the mark of a long wait between the two times, None when
    the history of ended agents was cut after the first."""
    ended: list[dict[str, Any]] = [json.loads(row) for row in store.redis.lrange(store.key(slug, "history"), 0, -1)]
    if len(ended) >= HISTORY_KEPT and ended[0]["ended_at"] > since_ms:
        return None
    ends = {
        row["name"]: row["ended_at"] for row in ended if row["lane"] in quiet.WORKERS and row["ended_at"] > since_ms
    }
    ends |= {agent.name: until_ms for agent in store.agents(slug) if agent.lane in quiet.WORKERS}
    resolved = agent_reads.resolutions(store.redis, slug, list(ends))
    waited = idle.stored_waits(store.redis, slug, resolved)
    kept = (_kept_ms(idle.history(waited[name]), since_ms, min(end, until_ms)) for name, end in ends.items())
    return sum(kept) / (60 * MINUTE_MS)


def run(work: Pass) -> list[str]:
    """Close the waiting tasks whose wait ended, then log or hand over each long wait of a worker by the gate mode."""
    opened: dict[str, str] = hash_pages.fields(work.store.redis, work.key(OPEN))
    closed = _close(work, opened)
    actions = [*closed.values()]
    mode = str(modes.configured(GATE, work.gates))  # pyright: ignore[reportUnknownMemberType]
    if mode == "off":
        return actions
    reading = record_step.as_one(
        work.store.redis,
        lambda: _waiting(work, closed) if hold_expiry.live(work.store.redis, "long-wait") else None,
        (f"{hold_expiry.KEY}:long-wait", work.store.key(work.slug, "hosts"), work.key(SEEN)),
        checked=False,
    )
    if reading is None:
        return actions
    waiting, stored, seen = reading
    kept, lines = dict[str, int](), list[gate_log.Row]()
    for agent, wait in waiting:
        try:
            start, reason = _long(work, agent, stored[agent.name], wait)
            if not reason:
                if raw := opened.get(agent.task):
                    _follow(work, agent, json.loads(raw), wait)
                continue
            kept[agent.name] = start
            if mode == "enforce":
                actions += _hand_over(work, agent, wait, reason, opened.get(agent.task))
            elif seen.starts.get(agent.name) != str(start):
                lines.append(_log(work, agent, reason))
                actions.append(f"would free the place of {agent.name}: {reason}")
        except Exception as exc:
            print(f"long wait of {agent.name} failed: {exc}", file=sys.stderr)
    if seen.count != len(kept) or any(seen.starts.get(name) != str(start) for name, start in kept.items()):
        _replace(work, kept, lines)
    return actions


def _waiting(
    work: Pass, closed: dict[str, str]
) -> tuple[list[tuple[AgentRecord, dict[str, Any]]], dict[str, dict[str, str]], Seen]:
    redis = work.store.redis
    agents = [
        agent
        for agent in work.agents
        if agent.task not in closed and quiet.holding(agent, work.reads.rows)  # pyright: ignore[reportUnknownMemberType]
    ]
    names = [agent.name for agent in agents]
    resolved = agent_reads.resolutions(redis, work.slug, names)
    held, seen = _held(work, names, resolved)
    waiting: list[tuple[AgentRecord, dict[str, Any]]] = []
    needed: idle.Resolved = {}
    for agent in agents:
        if not (wait := held.get(agent.name)) or wait["until"] <= work.now_ms:
            continue
        try:
            if _thing(wait)[0] not in KEPT and not why(wait, int(wait["at"]), work.now_ms):
                needed[agent.name] = resolved[agent.name]
            waiting.append((agent, wait))
        except Exception as exc:
            print(f"long wait of {agent.name} failed: {exc}", file=sys.stderr)
    stored: dict[str, dict[str, str]] = {agent.name: {} for agent, _ in waiting}
    stored.update(idle.stored_waits(redis, work.slug, needed))
    return waiting, stored, seen


def _held(work: Pass, names: list[str], resolved: idle.Resolved) -> tuple[dict[str, dict[str, Any]], Seen]:
    """The declared wait of each of ``names`` that has one and the long waits seen before, read in one call."""
    count: int
    found: list[list[str | None]]
    with work.store.redis.pipeline(transaction=False) as pipe:
        pipe.hlen(work.key(SEEN))
        if names:
            pipe.hmget(work.key(SEEN), names)
            pipe.mget([idle.key(work.slug, "wait", *resolved[name]) for name in names])
        count, *found = pipe.execute()
    starts, raws = found or [list[str | None](), list[str | None]()]
    held = {name: json.loads(raw) for name, raw in zip(names, raws, strict=True) if raw}
    return held, Seen({name: start for name, start in zip(names, starts, strict=True) if start}, count)


def _long(work: Pass, agent: AgentRecord, stored: dict[str, str], wait: dict[str, Any]) -> tuple[int, str]:
    start = int(wait["at"])
    if _thing(wait)[0] in KEPT:
        return start, ""
    if reason := why(wait, start, work.now_ms):
        return start, reason
    start = since(idle.history(stored), wait)
    if reason := why(wait, start, work.now_ms):
        return start, reason
    reason = why(wait, start, work.now_ms, draft=True)
    url = _green_draft(work, agent) if reason else ""
    return start, f"{reason}, and its draft {url} is green" if url else ""


def _green_draft(work: Pass, agent: AgentRecord) -> str:
    """The pull request of the agent's task while it is an open draft with nothing left to run or repair, '' otherwise
    and when GitHub gave no answer."""
    url: str = work.reads.rows[agent.task].get("pr_url") or ""
    pull = work.reads.github(url) if waits.PULL_URL.fullmatch(url) else None
    if pull is None or pull.state != "OPEN" or not pull.draft or not pull.resolved:
        return ""
    return "" if pull.red or pull.running or pull.checks_pending or pull.merge_problem else url


def _replace(work: Pass, kept: dict[str, int], lines: list[gate_log.Row]) -> None:
    """Store the long waits seen and the new log lines in one write, so a refused one has the next pass log again."""
    pipe = work.store.redis.pipeline()
    pipe.delete(work.key(SEEN))
    if kept:
        pipe.hset(work.key(SEEN), mapping=kept)
    if lines:
        quiet.queue_lines(pipe, work.key(LOGGED), lines)
    pipe.execute()


def _log(work: Pass, agent: AgentRecord, reason: str) -> gate_log.Row:
    who = Who(name=agent.name, task=agent.task)
    row = gate_log.Row.of(GATE.name, "observe", who, reason=reason, now_ms=work.now_ms)  # pyright: ignore[reportUnknownMemberType]
    gate_log.append(work.slug, row)  # pyright: ignore[reportUnknownMemberType]
    return row


def _hand_over(work: Pass, agent: AgentRecord, wait: dict[str, Any], reason: str, raw: str | None) -> list[str]:
    """Hang the agent's task on the waiting task its record ``raw`` names, or a new one, and ask once for its
    handoff."""
    record = json.loads(raw) if raw else _record(agent, wait)
    rows, waiting = work.reads.rows, record["waiting"]
    if rows.get(waiting, {}).get("state") == "done":
        return []
    if record["asked"]:
        return _follow(work, agent, record, wait)
    _save(work, agent.task, record)
    row = rows[agent.task]
    if waiting not in rows:
        work.ledger.add_task(work.slug, _waiting_task(row, waiting, reason), SENDER)
    depends: list[str] = (work.ledger.task(work.slug, agent.task) or row).get("depends_on") or []
    live = work.ledger.update_task(
        work.slug,
        agent.task,
        {"depends_on": list(dict.fromkeys([*depends, waiting]))},
        if_state=tuple(sorted(quiet.HELD)),
        if_match={"claimed_by": agent.name, "claim_generation": row.get("claim_generation", 0)},
    )
    if waiting not in (live.get("depends_on") or []):
        return []
    text = TEXT.format(task=agent.task, reason=reason, waiting=waiting, slug=work.slug)
    ref = f"{GATE.name}:{waiting}:{work.now_ms}"
    work.reads.inbox.send(SENDER, agent.seat or agent.name, text, ref=ref, task=agent.task)
    _save(work, agent.task, {**record, "asked": True})
    return [f"hung task {agent.task} on {waiting} and asked {agent.name} for its handoff: {reason}"]


def _follow(work: Pass, agent: AgentRecord, record: dict[str, Any], wait: dict[str, Any]) -> list[str]:
    """Hold the waiting task for the wait its agent declared last, when it declared another after it was asked."""
    if (_thing(record), record["until"]) != (_thing(wait), wait["until"]):
        _save(work, agent.task, {**record, **_kept(agent, wait)})
    return []


def _record(agent: AgentRecord, wait: dict[str, Any]) -> dict[str, Any]:
    waiting = f"{agent.task[:47]}-wait-{int(wait['at']) // 1000}"
    return {"waiting": waiting, "asked": False, **_kept(agent, wait)}


def _kept(agent: AgentRecord, wait: dict[str, Any]) -> dict[str, Any]:
    """What the waiting task is held for: the thing, its end at the latest, and the agent with its whole wait, which
    name the receipt of an install."""
    return {"on": wait.get("on"), "until": wait["until"], "by": agent.name, "held": wait}


def parked(store: Any, slug: str, task: str, name: str, held: dict[str, Any]) -> bool:
    """Whether ``task`` hangs on the wait ``held`` that ``name`` declared, though that agent may be gone."""
    raw = store.redis.hget(store.key(slug, OPEN), task)
    record: dict[str, Any] = json.loads(raw) if raw else {}
    return (record.get("by"), record.get("held")) == (name, held)


def _save(work: Pass, task: str, record: dict[str, Any]) -> None:
    work.store.redis.hset(work.key(OPEN), task, json.dumps(record))


def _waiting_task(row: dict[str, Any], waiting: str, reason: str) -> dict[str, Any]:
    return {
        "task": waiting,
        "title": "Holds a parked task until its wait ends",
        "lane": LANE,
        "kind": "ops",
        "phase": row.get("phase", ""),
        "description": (
            f"A waiting task and no work. Task {row['id']} hangs on it because its agent only waited: {reason}. The "
            "swarm closes it when that wait ends and nobody claims it."
        ),
        "contract": {
            "must": f"The wait of task {row['id']} has ended",
            "check": "the long waits step of the swarm tick",
            "judge": SENDER,
        },
        "not_duplicate": NOT_DUPLICATE,
    }


def _close(work: Pass, opened: dict[str, str]) -> dict[str, str]:
    """Close each waiting task of ``opened`` whose wait ended, forget one that is already closed, and return a line for
    each under the task that hung on it. A record saved again is replaced in ``opened`` too."""
    closed: dict[str, str] = {}
    for task, raw in list(opened.items()):
        record = json.loads(raw)
        try:
            ended = _ended(work, record)
            if ended and _finished(work, record["waiting"], ended):
                work.store.redis.hdel(work.key(OPEN), task)
                closed[task] = f"closed the waiting task {record['waiting']}: {ended}"
            elif json.dumps(record) != raw:
                _save(work, task, record)
                opened[task] = json.dumps(record)
        except Exception as exc:
            print(f"waiting task {record['waiting']} failed: {exc}", file=sys.stderr)
    return closed


def _finished(work: Pass, waiting: str, ended: str) -> bool:
    """Whether no waiting task is left open: closed here, closed by someone before, or gone from the ledger."""
    row = work.reads.rows.get(waiting)
    if row is None or row.get("state") == "done":
        return True
    fields = {**done_gate.DONE, "proof": {"command": "the long waits step of the swarm tick", "output": ended}}
    texts = {waiting: f"The wait ended: {ended}."}
    if waiting not in work.ledger.finish_tasks(work.slug, texts, fields, SENDER, CLOSABLE):
        return False
    row["state"] = "done"
    return True


def _ended(work: Pass, record: dict[str, Any]) -> str:
    """What ended the wait of a waiting task, its own time at the latest, or '' while it holds."""
    reads = work.reads
    if work.now_ms >= record["until"]:
        return "its time passed"
    if not record["on"]:
        return ""
    if record["on"]["kind"] == "install":
        return install_wait.resolution(work.store.redis, work.slug, record.get("by", ""), record.get("held", {}))
    return waits.resolution(record["on"], reads.rows, reads.inbox, reads.github, reads.reread, False, reads.verdicts)
