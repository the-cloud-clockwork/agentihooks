"""The master loop digest: the computed duties of a swarm's master seat, sent as one inbox item every twenty minutes.

From one pass snapshot it lists the focus records whose tasks are all claimed, in a pull request or done, the open
urgent tasks, the blockers of every focused open pull request, the green unqueued pull requests of focused or urgent
tasks and the pull request tasks whose owner is gone. It reports evidence only and changes nothing.
"""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any

from scripts.inbox.outbox import stable_id
from scripts.inbox.store import InboxError
from scripts.swarm import ready, stall_watch
from scripts.swarm.health import focus_check
from scripts.swarm.health.findings import MINUTE_MS
from scripts.swarm.ledger_events import PullRequest
from scripts.swarm.store import AgentRecord
from scripts.tick.deadline import Deadline
from scripts.tick.ports.contracts import Inbox

STEP = "master loop"
MARK = "master-loop-sent"
WINDOW_MS = 1_200_000
HELD = frozenset({"claimed", "pr"})
SETTLED = HELD | {"done"}
URGENT = "urgent"
OPEN = "OPEN"
CONFLICTING = "CONFLICTING"
UNKNOWN = "pull request view unknown"
NONE = "none"
HEADER = "Master loop duties for swarm {slug}, computed by the tick from this pass. Evidence only: nothing was changed."
SECTIONS = (
    "Focus records ready to move on, every task claimed, in a pull request or done",
    "Urgent tasks",
    "Open pull requests of focused tasks and their blockers",
    "Green unqueued pull requests of focused or urgent tasks",
    "Pull request tasks whose owner is gone",
)


@dataclass(frozen=True)
class Snapshot:
    doc: dict[str, Any]
    pulls: Mapping[str, PullRequest | None]
    agents: Sequence[AgentRecord]
    live: frozenset[str]
    hget: Callable[[str, str], Any]
    now_ms: int


@dataclass(frozen=True)
class Focus:
    target: str
    members: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class Urgent:
    task: str
    state: str
    owner: str


@dataclass(frozen=True)
class Pull:
    task: str
    url: str
    blockers: tuple[str, ...]


@dataclass(frozen=True)
class Green:
    task: str
    url: str


@dataclass(frozen=True)
class Gone:
    task: str
    url: str
    owner: str


@dataclass(frozen=True)
class Digest:
    focus: tuple[Focus, ...]
    urgent: tuple[Urgent, ...]
    pulls: tuple[Pull, ...]
    green: tuple[Green, ...]
    gone: tuple[Gone, ...]


def _state(task: dict[str, Any]) -> str:
    return task.get("state") or "open"


def _held(task: dict[str, Any]) -> bool:
    return _state(task) in HELD and bool(task.get("pr_url"))


def _open(pull: PullRequest | None) -> bool:
    return pull is None or pull.state == OPEN


def _awaiting(task: dict[str, Any]) -> bool:
    return bool(ready.awaiting(task))  # pyright: ignore[reportUnknownArgumentType, reportUnknownMemberType]


def members(doc: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    """Every focus record target of the ledger ``doc`` with the tasks the focus membership resolver puts under it."""
    records: list[dict[str, Any]] = doc.get("freezes") or []
    targets = sorted({record["target"] for record in records if record.get("verb") == "focus"})
    if not targets:
        return {}
    seen = focus_check.view(doc, "")  # pragma: no mutate
    return {target: focus_check.under(target, seen) for target in targets}


def _ready(focused: dict[str, list[dict[str, Any]]]) -> tuple[Focus, ...]:
    found: list[Focus] = []
    for target, tasks in focused.items():
        states = tuple(sorted((task["id"], _state(task)) for task in tasks))
        if states and all(state in SETTLED for _, state in states):
            found.append(Focus(target, states))
    return tuple(found)


def _checks(pull: PullRequest) -> list[str]:
    found: list[str] = []
    if pull.draft:
        found.append("draft")
    if pull.mergeable == CONFLICTING:
        found.append("merge conflict")
    failed = [str(name) for name in pull.failed]  # pyright: ignore[reportUnknownMemberType, reportUnknownVariableType, reportUnknownArgumentType]
    if pull.red:
        found.append(f"failed required checks: {', '.join(failed)}" if failed else "failed required checks")
    if pull.required_pending or pull.running:
        found.append("required checks running")
    elif not pull.resolved:
        found.append("required checks unresolved")
    if pull.merge_problem:
        found.append(f"merge problem: {pull.merge_problem}")
    if pull.unpassed_gate:
        found.append(f"gate not passed: {pull.unpassed_gate}")
    return found


def blockers(task: dict[str, Any], pull: PullRequest | None, rows: Mapping[str, dict[str, Any]]) -> tuple[str, ...]:
    """What holds the pull request ``pull`` of ``task`` back, with its queue and release state and the open
    dependencies the ledger ``rows`` name; an unknown pull request is only unknown."""
    if pull is None:
        return (UNKNOWN,)
    depends: list[str] = task.get("depends_on") or []
    waits = [dep for dep in depends if _state(rows.get(dep) or {}) != "done"]
    return (
        *_checks(pull),
        "queued" if pull.queued else "not queued",
        "released for merge" if _awaiting(task) else "not released for merge",
        f"waits on {', '.join(waits)}" if waits else "no open dependency",
    )


def _green(task: dict[str, Any], pull: PullRequest | None) -> bool:
    return pull is not None and pull.state == OPEN and not pull.queued and not _checks(pull) and not _awaiting(task)


def _hive(snap: Snapshot) -> Callable[[AgentRecord | None], bool]:
    probe = SimpleNamespace(store=SimpleNamespace(redis=SimpleNamespace(hget=snap.hget)), now_ms=snap.now_ms)
    return lambda agent: bool(stall_watch._hive_live(probe, agent))  # pyright: ignore[reportPrivateUsage, reportUnknownMemberType]


def _gone(task: dict[str, Any], snap: Snapshot, hive: Callable[[AgentRecord | None], bool], grace_ms: int) -> bool:
    owner = task.get("claimed_by")
    if _awaiting(task) or owner in snap.live:
        return False
    agent = next((a for a in snap.agents if a.name == owner and a.task == task["id"]), None)
    return not hive(agent) and snap.now_ms - stall_watch._owner_since(agent) >= grace_ms  # pyright: ignore[reportPrivateUsage]


def digest(snap: Snapshot) -> Digest:
    """The five sections of the master seat's duties computed from the pass snapshot ``snap``, each in task id order."""
    rows: list[dict[str, Any]] = sorted(snap.doc.get("tasks") or [], key=lambda task: str(task["id"]))
    by_id = {task["id"]: task for task in rows}
    focused = members(snap.doc)
    inside = {task["id"] for tasks in focused.values() for task in tasks}
    urgent = {task["id"] for task in rows if task.get("rank") == URGENT}
    watched = inside | urgent
    held = [(task, snap.pulls.get(task["pr_url"])) for task in rows if _held(task)]
    hive, grace_ms = _hive(snap), stall_watch.limits().owner * MINUTE_MS  # pyright: ignore[reportUnknownMemberType]
    return Digest(
        _ready(focused),
        tuple(
            Urgent(task["id"], _state(task), task.get("claimed_by") or "")
            for task in rows
            if task["id"] in urgent and _state(task) != "done"
        ),
        tuple(
            Pull(task["id"], task["pr_url"], blockers(task, pull, by_id))
            for task, pull in held
            if task["id"] in inside and _open(pull)
        ),
        tuple(Green(task["id"], task["pr_url"]) for task, pull in held if task["id"] in watched and _green(task, pull)),
        tuple(
            Gone(task["id"], task["pr_url"], task.get("claimed_by") or "")
            for task, pull in held
            if _open(pull) and _gone(task, snap, hive, grace_ms)
        ),
    )


def text(slug: str, found: Digest) -> str:
    """The inbox item text for swarm ``slug`` holding every section of ``found``, an empty one saying none."""
    sections = (
        [f"{row.target}: {', '.join(f'{task} {state}' for task, state in row.members)}" for row in found.focus],
        [f"{row.task} {row.state}, owner {row.owner or NONE}" for row in found.urgent],
        [f"{row.task} {row.url}: {'; '.join(row.blockers)}" for row in found.pulls],
        [f"{row.task} {row.url}" for row in found.green],
        [f"{row.task} {row.url}, owner {row.owner or NONE}" for row in found.gone],
    )
    lines = [HEADER.format(slug=slug)]
    for number, (title, rows) in enumerate(zip(SECTIONS, sections), 1):
        lines.append(f"{number}. {title}:")
        lines += [f"- {row}" for row in rows or [NONE]]
    return "\n".join(lines)


def due(last: str | None, now_ms: int) -> bool:
    """Whether a window is due at ``now_ms``: none was sent, or twenty minutes passed since the ``last`` sent."""
    return not last or now_ms - int(last) >= WINDOW_MS


def item_id(slug: str, last: str | None) -> str:
    """The item id fixed by swarm ``slug`` and the window that follows the ``last`` sent one."""
    return stable_id(STEP, slug, last or "")


def ref(slug: str, last: str | None) -> str:
    """The item ref naming swarm ``slug``, this step and the window that follows the ``last`` sent one."""
    return f"{slug}:master-loop:{last or 'first'}"


def deliver(inbox: Inbox, deadline: Deadline, slug: str, last: str | None, body: str) -> tuple[bool, str]:
    """Send ``body`` to the master seat of ``slug`` under this window's identity and return whether the store holds
    this window's item, a repeat answering the item it already held, with the action line. A live slave of the
    master seat takes the item instead by the ordinary inbox reroute, so either address closes the window."""
    from scripts.swarm_v2 import slave_seats

    wanted, named, seat = item_id(slug, last), ref(slug, last), f"master@{slug}"
    try:
        answer = inbox.send(seat, body, deadline=deadline, ref=named, item_id=wanted)
    except (InboxError, TimeoutError) as exc:
        return False, f"could not send the master loop duties to {seat}: {exc}"
    held = (getattr(answer, "id", None), getattr(answer, "ref", None), getattr(answer, "address", None))
    accepted = {seat, slave_seats.slave_seat_address(slug, seat)}
    if held[:2] == (wanted, named) and held[2] in accepted:
        return True, f"sent the master loop duties to {held[2]}"
    return False, f"message {wanted} holds another item; the master loop window stays open"
