"""Swarm health: ledger events, the agent registry and tool activity in, coordination-failure findings out.

The calculator only reports; the master diagnoses and the operator decides.
"""

import dataclasses
import os
from collections import Counter
from collections.abc import Mapping
from dataclasses import asdict, dataclass, fields
from typing import Any

from scripts import quota_state
from scripts.swarm import naming
from scripts.swarm_ledger import ledger_kinds

NOT_TRANSITIONS = ("joined", "left", "task started", "launch failed")
HELD = ("claimed", "pr")
SETTLED = ("checked", "priority cleared")
MINUTE_MS = 60_000
ENV = {
    "ceremony_min": "AGENTIHOOKS_HEALTH_CEREMONY_MIN",
    "ceremony_ratio": "AGENTIHOOKS_HEALTH_CEREMONY_RATIO",
    "self_queued": "AGENTIHOOKS_HEALTH_SELF_QUEUED",
    "reruns": "AGENTIHOOKS_HEALTH_RERUNS",
    "review_rounds": "AGENTIHOOKS_HEALTH_REVIEW_ROUNDS",
    "idle_ticks": "AGENTIHOOKS_HEALTH_IDLE_TICKS",
    "stale_minutes": "AGENTIHOOKS_HEALTH_STALE_MINUTES",
    "stalled_minutes": "AGENTIHOOKS_HEALTH_STALLED_MINUTES",
    "watch_min": "AGENTIHOOKS_HEALTH_WATCH_MIN",
    "watch_ratio": "AGENTIHOOKS_HEALTH_WATCH_RATIO",
    "master_watch_min": "AGENTIHOOKS_HEALTH_MASTER_WATCH_MIN",
    "master_watch_ratio": "AGENTIHOOKS_HEALTH_MASTER_WATCH_RATIO",
    "cooldown_minutes": "AGENTIHOOKS_HEALTH_COOLDOWN_MINUTES",
    "drain_minutes": "AGENTIHOOKS_HEALTH_DRAIN_MINUTES",
    "drain_left": "AGENTIHOOKS_HEALTH_DRAIN_LEFT",
    "ci_behind_minutes": "AGENTIHOOKS_HEALTH_CI_BEHIND_MINUTES",
}
CI_BEHIND_MINUTES = 20


@dataclass(frozen=True)
class Limits:
    ceremony_min: int = 20
    ceremony_ratio: int = 12
    self_queued: int = 3
    reruns: int = 2
    review_rounds: int = 3
    idle_ticks: int = 3
    stale_minutes: int = 30
    stalled_minutes: int = 10
    watch_min: int = 20
    watch_ratio: int = 5
    master_watch_min: int = 60
    master_watch_ratio: int = 15
    cooldown_minutes: int = 60
    drain_minutes: int = 10
    drain_left: int = quota_state.DRAIN_LEFT


@dataclass(frozen=True)
class Finding:
    kind: str
    subject: str
    summary: str
    evidence: tuple
    threshold: str
    measure: int = 0
    basis: str = dataclasses.field(default="", compare=False)
    links: tuple = ()
    evidence_identity: tuple | None = None
    metrics: tuple = ()
    rows: tuple[dict[str, object], ...] = dataclasses.field(default=(), compare=False)
    rows_total: int = dataclasses.field(default=0, compare=False)
    last_outcome: str = dataclasses.field(default="", compare=False)

    @property
    def id(self):
        return f"{self.kind.replace(' ', '-')}/{self.subject}"

    def as_dict(self) -> dict[str, Any]:
        """The finding as status and the page read it; rows appear once attached."""
        found = asdict(self)
        del found["measure"], found["basis"], found["evidence_identity"], found["metrics"]
        if not self.links:
            del found["links"]
        else:
            found["links"] = list(self.links)
        if not self.last_outcome:
            del found["rows"], found["rows_total"], found["last_outcome"]
        else:
            found["rows"] = list(found["rows"])
        return {**found, "evidence": list(self.evidence)}


def limits(environ=None):
    env = os.environ if environ is None else environ
    values = {}
    for field in fields(Limits):
        raw = env.get(ENV[field.name], "")
        if raw.isdigit() and int(raw) > 0:
            values[field.name] = int(raw)
    return Limits(**values)


def ci_behind_minutes(environ: Mapping[str, str] | None = None) -> int:
    """Whole minutes the lab may run behind on pull request grading before the Doctor reports it, from its environment
    variable when that holds a positive whole number."""
    raw = (os.environ if environ is None else environ).get(ENV["ci_behind_minutes"])
    return int(raw) if raw and raw.isdigit() and int(raw) > 0 else CI_BEHIND_MINUTES


def findings(
    ledger: dict[str, Any],
    agents: list[dict[str, Any]],
    activity: dict[str, dict[str, Any]],
    limits: Limits,
    waiting: frozenset[str] = frozenset(),
    green: frozenset[str] = frozenset(),
    talk: dict[str, int] | None = None,
) -> list[Finding]:
    events = ledger.get("_meta", {}).get("events", [])
    tasks = {t["id"]: t for t in ledger.get("tasks", [])}
    return [
        *ceremony(events, tasks, limits, green, talk),
        *scope_inflation(events, tasks, limits),
        *proof_loops(events, tasks, limits, ledger.get("review_rounds", {})),
        *failed_launches(events, tasks),
        *idle_with_claim(agents, tasks, limits, waiting),
        *waiting_on_input(agents, tasks),
        *master_blocked_on_prompt(agents),
        *stalled(agents, limits),
        *master_rc(agents),
        *master_fallback_auth(agents),
        *master_headless(agents),
        *missing_skills(agents),
        *stale_claims(agents, tasks, limits),
        *over_monitoring(activity, limits),
    ]


def _plural(n, word):
    return f"{n} {word}" if n == 1 else f"{n} {word}s"


def target_task(target: str | None) -> str:
    """The task id a ledger target names, or an empty string for any other target or none."""
    return target.split("/", 1)[1] if target and target.startswith("tasks/") else ""


def _is_master(by):
    return naming.lane_of(by) == "master"


def _is_worker(by: str) -> bool:
    return naming.lane_of(by) in ("eng", "ci", "review")


def _title(tasks, tid):
    return tasks.get(tid, {}).get("title") or tid


def has_outcome(task: dict[str, Any]) -> bool:
    """Whether a done task closed with the merged pull request, landed commit or proof its kind needs."""
    if task.get("state") != "done":
        return False
    if task.get("pr_url") or ledger_kinds.landed_commit(task):
        return True
    return ledger_kinds.kind(task) in ledger_kinds.NEEDS and not ledger_kinds.unmet(task)


def _is_dispatcher(by):
    return naming.lane_of(by) == "dispatch"


def _decided(events):
    commented = {(e["by"], e["target"]) for e in events if e.get("kind") == "comment added"}
    settled = {
        (e["by"], e["target"]) for e in events if e.get("kind") in SETTLED and (e["by"], e["target"]) in commented
    }
    return Counter(by for by, _ in settled if _is_dispatcher(by))


def ceremony(events, tasks, limits, green=frozenset(), talk=None):
    finished = {tid for tid, t in tasks.items() if has_outcome(t)}
    moves = Counter(e["by"] for e in events if e.get("kind") not in NOT_TRANSITIONS)
    closed = Counter(e["by"] for e in events if e.get("kind") == "task done" and target_task(e["target"]) in finished)
    decided = _decided(events)
    delivering = {tasks[tid].get("claimed_by") for tid in (*green, *finished) if tid in tasks}
    found = []
    for by, count in sorted(moves.items()):
        if not naming.lane_of(by) or by in delivering or (talk is not None and _is_worker(by)):
            continue
        outcomes = len(finished) if _is_master(by) else closed[by] + decided[by]
        if count >= limits.ceremony_min and count / max(outcomes, 1) > limits.ceremony_ratio:
            found.append(
                Finding(
                    "ceremony",
                    by,
                    "more ledger transitions than outcomes",
                    (f"{count} ledger transitions", _plural(outcomes, "outcome")),
                    f"at least {limits.ceremony_min} transitions and more than {limits.ceremony_ratio} per outcome",
                    count,
                )
            )
    return found + over_budget(talk or {})


def over_budget(talk):
    from scripts.gates.talk import BUDGET

    return [
        Finding(
            "ceremony",
            by,
            "talked past the budget since its last outcome",
            (f"{_plural(count, 'talk write')} since its last outcome",),
            f"more than {BUDGET} talk writes between outcomes",
            count,
        )
        for by, count in sorted(talk.items())
        if _is_worker(by) and count > BUDGET
    ]


def _gain(task):
    gain = task.get("gain")
    return gain if isinstance(gain, (int, float)) and not isinstance(gain, bool) else None


def scope_inflation(events, tasks, limits):
    queued = {}
    for e in events:
        tid = target_task(e.get("target"))
        if e.get("kind") == "added" and _is_worker(e["by"]) and tid in tasks:
            queued.setdefault(e["by"], []).append(tid)
    found = []
    for by, ids in sorted(queued.items()):
        gains = [_gain(tasks[tid]) or 0 for tid in ids]
        if len(ids) < limits.self_queued or any(b > a for a, b in zip(gains, gains[1:])):
            continue
        listed = tuple(
            f"{_title(tasks, tid)}, gain {_gain(tasks[tid]):g}"
            if _gain(tasks[tid]) is not None
            else f"{_title(tasks, tid)}, no gain stated"
            for tid in ids
        )
        found.append(
            Finding(
                "scope inflation",
                by,
                f"queued {len(ids)} tasks for its own lane",
                listed,
                f"{limits.self_queued} self queued tasks whose gain never rose",
                len(ids),
            )
        )
    return found


def proof_loops(
    events: list[dict], tasks: dict[str, dict], limits: Limits, reviews: dict[str, dict[str, int]]
) -> list[Finding]:
    claims, reruns = _lives(events)
    rounds = {tid: max(reviews.get(tid, {}).values(), default=0) for tid in tasks}
    found = []
    for tid in tasks:
        if tasks[tid].get("state") == "done":
            continue
        if reruns[tid] > limits.reruns or rounds[tid] > limits.review_rounds:
            found.append(
                Finding(
                    "proof loop",
                    tid,
                    "reruns or review rounds over the cap",
                    (
                        f"task {_title(tasks, tid)}",
                        f"started {_plural(claims[tid], 'time')} ({_plural(reruns[tid], 'rerun')})",
                        _plural(rounds[tid], "review round"),
                    ),
                    f"more than {limits.reruns} reruns or {limits.review_rounds} review rounds",
                    reruns[tid] + rounds[tid],
                )
            )
    return found


def _lives(events: list[dict]) -> tuple[Counter, Counter]:
    starts, reruns, heads = Counter(), Counter(), {}
    for e in sorted((e for e in events if e.get("kind") == "task started"), key=lambda e: e["at"]):
        tid = target_task(e["target"])
        head, last = e.get("head"), heads.get(tid)
        moved = head is not None and last is not None and head != last
        if starts[tid] and not e.get("after") and not moved:
            reruns[tid] += 1
        starts[tid] += 1
        heads[tid] = head
    return starts, reruns


def failed_launches(events: list[dict], tasks: dict) -> list[Finding]:
    failed = [e for e in events if e.get("kind") == "launch failed"]
    counts = Counter(target_task(e["target"]) for e in failed)
    return [
        Finding(
            "failed launch",
            tid,
            "repeated launches failed before an agent life started",
            (
                f"task {_title(tasks, tid)}",
                f"{count} failed launches",
                *sorted({e["error"] for e in failed if target_task(e["target"]) == tid}),
            ),
            "at least 2 failed launches",
            count,
        )
        for tid, count in counts.items()
        if tid in tasks and count >= 2
    ]


def idle_with_claim(agents, tasks, limits, waiting=frozenset()):
    found = []
    for a in agents:
        held = tasks.get(a.get("task"), {})
        if a.get("lane") == "master" or held.get("state") not in HELD or a.get("idle_ticks", 0) < limits.idle_ticks:
            continue
        if held["id"] in waiting:
            continue
        found.append(
            Finding(
                "idle with claim",
                a["name"],
                f"idle for {a['idle_ticks']} ticks while holding a task",
                (f"task {_title(tasks, held['id'])} ({held['state']})",),
                f"{limits.idle_ticks} idle ticks",
                a["idle_ticks"],
            )
        )
    return found


def waiting_on_input(agents: list[dict], tasks: dict[str, dict]) -> list[Finding]:
    found = []
    for agent in agents:
        held = tasks.get(agent.get("task"), {})
        ticks = agent.get("input_ticks", 0)
        if held.get("state") not in HELD or ticks <= 3 or not agent.get("input_prompt"):
            continue
        found.append(
            Finding(
                "waiting on input",
                agent["name"],
                f"waiting on input for {ticks} ticks while holding a task",
                (f"prompt: {agent['input_prompt']}", f"task {_title(tasks, held['id'])} ({held['state']})"),
                "more than 3 consecutive ticks waiting on input",
                ticks,
            )
        )
    return found


def master_blocked_on_prompt(agents: list[dict]) -> list[Finding]:
    found = []
    for agent in agents:
        if agent.get("lane") != "master" or not agent.get("input_prompt") or agent["input_ticks"] <= 3:
            continue
        found.append(
            Finding(
                "master blocked on prompt",
                agent.get("seat") or agent["name"],
                f"the master pane has waited on a question prompt for {agent['input_ticks']} ticks",
                (f"prompt: {agent['input_prompt']}", f"agent {agent['name']}"),
                "more than 3 consecutive ticks on a question prompt",
                agent["input_ticks"],
            )
        )
    return found


def stalled(agents: list[dict], limits: Limits) -> list[Finding]:
    found = []
    for agent in agents:
        minutes = agent.get("tool_quiet_minutes")
        if agent.get("pane_state") != "working" or minutes is None or minutes < limits.stalled_minutes:
            continue
        found.append(
            Finding(
                "stalled",
                agent["name"],
                f"busy with no tool call for {minutes} minutes",
                (f"pane working; task {agent.get('task', '')}",),
                f"{limits.stalled_minutes} minutes without a tool call",
                minutes,
            )
        )
    return found


def master_rc(agents: list[dict]) -> list[Finding]:
    found = []
    for agent in agents:
        failed = agent.get("remote_control_failure")
        if agent.get("lane") != "master" or not failed or failed["at"] < agent.get("started_at", 0):
            continue
        found.append(
            Finding(
                "master-rc",
                agent.get("seat") or agent["name"],
                "Remote Control failed on the master, phone access lost",
                (f"notice: {failed['message']}", f"agent {agent['name']}"),
                "a Remote Control failure notice since the master started",
                1,
            )
        )
    return found


def master_fallback_auth(agents: list[dict]) -> list[Finding]:
    found = []
    for agent in agents:
        if (
            agent.get("lane") != "master"
            or agent.get("seat", "").partition("@")[0] not in ("", "master")
            or agent.get("desired_route_kind") != "interactive"
            or agent.get("route_kind") in ("interactive", "master-login")
            or agent.get("state") in ("finished", "ended")
        ):
            continue
        found.append(
            Finding(
                "master-fallback-auth",
                agent.get("seat") or agent["name"],
                "master on fallback auth, phone access lost",
                (f"route: {agent.get('route_kind', 'subscription')}", f"agent {agent['name']}"),
                "the master desires interactive authentication but runs on fallback authentication",
                1,
            )
        )
    return found


def master_headless(agents: list[dict]) -> list[Finding]:
    found = []
    for agent in agents:
        placed = agent.get("profile_decision", {}).get("master_placement", {})
        if agent.get("lane") != "master" or agent.get("state") in ("finished", "ended") or not placed.get("headless"):
            continue
        found.append(
            Finding(
                "master-headless",
                agent.get("seat") or agent["name"],
                "master runs on a headless hive",
                (f"hive: {placed['hive']}", f"agent {agent['name']}"),
                "the master is not on a headed hive",
                1,
            )
        )
    return found


def missing_skills(agents: list[dict[str, Any]]) -> list[Finding]:
    """One finding per front door skill nobody ships that a live agent's home was rendered without."""
    near: dict[str, str] = {}
    lacking: dict[str, list[tuple[str, str]]] = {}
    for agent in agents:
        validation = (agent.get("profile_decision") or {}).get("validation") or {}
        if agent.get("state") in ("finished", "ended"):
            continue
        for skill, nearest in validation.get("missing_skills", {}).items():
            near[skill] = nearest
            lacking.setdefault(skill, []).append((validation["profile"], agent["name"]))
    return [
        Finding(
            "missing skill",
            skill,
            f"profiles {', '.join(sorted({profile for profile, _ in held}))} name the skill {skill}, which nobody ships",
            (f"nearest: {near[skill]}", f"agents {', '.join(sorted(name for _, name in held))}"),
            "every skill a profile names ships with the package, a bundle or a plugin",
            len(held),
        )
        for skill, held in sorted(lacking.items())
    ]


def stale_claims(agents, tasks, limits):
    found = []
    for a in agents:
        quiet = a.get("quiet_minutes")
        if quiet is None or quiet < limits.stale_minutes:
            continue
        found.append(
            Finding(
                "stale claim",
                a["task"],
                f"no progress for {_plural(quiet, 'minute')}",
                (f"task {_title(tasks, a['task'])}", f"claimed by {a['name']}", _last_nudge(a)),
                f"{_plural(limits.stale_minutes, 'minute')} without progress",
                quiet,
            )
        )
    return found


def _last_nudge(agent):
    minutes = agent.get("last_nudge_minutes")
    if minutes is None:
        return "no stale nudge sent"
    return f"last stale nudge {_plural(minutes, 'minute')} ago"


def watch_limits(by, limits):
    if _is_master(by):
        return limits.master_watch_min, limits.master_watch_ratio
    return limits.watch_min, limits.watch_ratio


def over_watched(counts, least, ratio):
    return counts["since"] > least and counts["watch"] / max(counts["act"], 1) > ratio


def over_monitoring(activity, limits):
    found = []
    for by, counts in sorted(activity.items()):
        least, ratio = watch_limits(by, limits)
        if over_watched(counts, least, ratio):
            found.append(
                Finding(
                    "over monitoring",
                    by,
                    "more watch calls than actions",
                    (
                        f"{counts['since']} watch calls since the last action",
                        f"{counts['watch']} watch calls",
                        _plural(counts["act"], "action"),
                    ),
                    f"more than {least} watch calls since the last action and more than {ratio} per action",
                    counts["since"],
                )
            )
    return found
