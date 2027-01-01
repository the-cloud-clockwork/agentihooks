from __future__ import annotations

import json
import subprocess
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING, Any, Protocol

from scripts.ci_lab import named_heads, pass_times, rerun_rows, retired_checks
from scripts.ci_lab.outcomes import DROPPED
from scripts.ci_lab.queue_steps import Change
from scripts.ci_lab.store import PREFIX
from scripts.ci_lab.units import Priority
from scripts.github_app import GitAuthRefused

if TYPE_CHECKING:
    from scripts.ci_lab.grade_state import State
    from scripts.ci_lab.scheduler import Scheduler
    from scripts.inbox.record_store import Commands

REPLACEMENTS = f"{PREFIX}merged:replacements"
RETIRING = f"{PREFIX}merged:retiring"
INDEX = f"{PREFIX}merged:index:"
SEQUENCE = f"{PREFIX}merged:sequence:"
CURSORS = f"{PREFIX}merged:cursors"
REGISTERED = f"{PREFIX}merged:registered"
LOOKUPS_PER_PASS = 8
LANE_HELD_MS = 4 * 60 * 60_000


def _register(redis: Commands, keys: Sequence[str], args: Sequence[Any]) -> int:
    replaced, index, sequence, registered = keys
    field, proof, repo, run = args
    added = redis.hset(replaced, field, proof)
    if added:
        redis.zadd(index, {field: -redis.incr(sequence)})
    redis.hset(registered, repo, run)
    return added


def _unlane(redis: Commands, keys: Sequence[str], args: Sequence[Any]) -> int:
    return redis.delete(keys[0]) if redis.get(keys[0]) == args[0] else 0


class Demand(Protocol):
    @property
    def jobs(self) -> tuple[str, ...]: ...


@dataclass(frozen=True)
class Ports:
    engine: Scheduler
    origins: Callable[[], dict[str, dict[str, Any]]]
    reaches: Callable[[str, str], bool]
    contributions: Callable[[list[str]], Sequence[Demand]]
    drop: Callable[[str], None]
    forget: Callable[[str], None]


@dataclass(frozen=True)
class Replacement:
    run: str
    repo: str
    head: str


@dataclass(frozen=True)
class Retirement:
    run: str
    repo: str
    head: str
    lane: str
    jobs: list[str]
    replacement: str


def register(engine: Scheduler, run: str, lane: str) -> None:
    from scripts.ci_lab import scheduler as s

    state = engine.grade(run)
    if state is None:
        return
    engine.queue.retain([slot.job for slot in state.units.values() if slot.job])
    if state.tier != Priority.PROMOTION or lane != s.DEV or state.ref or state.superseded:
        return
    if engine.client.get(f"{s.LANES}{state.repo}|{lane}|{state.tier}") != run:
        return
    proof = Replacement(run, state.repo, state.head)
    Change(engine.client, _register)(
        keys=[REPLACEMENTS, INDEX + state.repo, SEQUENCE + state.repo, REGISTERED],
        args=[f"{state.repo}|{state.head}", json.dumps(asdict(proof)), state.repo, run],
    )


def replacements(engine: Scheduler, repositories: set[str]) -> None:
    from scripts.ci_lab import scheduler as s

    for repo in sorted(repositories):
        run = engine.client.get(f"{s.LANES}{repo}|{s.DEV}|{int(Priority.PROMOTION)}")
        if run is not None and (engine.client.hget(REGISTERED, repo) != run or not engine.client.exists(REPLACEMENTS)):
            register(engine, run, s.DEV)


def _lookups(engine: Scheduler, repo: str, runs: list[str]) -> dict[str, list[Replacement]]:
    count = int(engine.client.zcard(INDEX + repo))
    total = count * len(runs)
    if not total:
        return {}
    cursor = int(engine.client.hget(CURSORS, repo) or 0) % total
    lookups: dict[str, list[Replacement]] = {}
    for step in range(min(LOOKUPS_PER_PASS, total)):
        position = (cursor + step) % total
        proof_index, run_index = divmod(position, len(runs))
        fields = engine.client.zrange(INDEX + repo, proof_index, proof_index)
        if fields and (raw := engine.client.hget(REPLACEMENTS, fields[0])) is not None:
            lookups.setdefault(runs[run_index], []).append(Replacement(**json.loads(raw)))
    engine.client.hset(CURSORS, repo, (cursor + min(LOOKUPS_PER_PASS, total)) % total)
    return lookups


def _replaced(engine: Scheduler, repo: str, head: str, proofs: list[Replacement]) -> str:
    descends: Callable[[str, str, str], bool] | None = getattr(engine.ports.expander, "descends", None)
    if descends is None:
        return ""
    for proof in proofs:
        if proof.repo == repo and proof.head != head and descends(repo, head, proof.head):
            return proof.run
    return ""


def select(ports: Ports) -> list[Retirement]:
    engine = ports.engine
    origins = ports.origins()
    groups = {run: origin for run, origin in origins.items() if origin["tier"] == Priority.QUEUE and not origin["ref"]}
    repositories = {origin["repo"] for origin in groups.values()}
    replacements(engine, repositories)
    selected: list[Retirement] = []
    for repo in sorted(repositories):
        try:
            carried = engine.ports.expander.groups(repo)
            eligible = {
                run: origin
                for run, origin in groups.items()
                if origin["repo"] == repo and origin["head"] not in carried and ports.reaches(repo, origin["head"])
            }
            proofs = _lookups(engine, repo, sorted(eligible))
            candidates: list[Retirement] = []
            for run, origin in eligible.items():
                head = origin["head"]
                replacement = _replaced(engine, repo, head, proofs.get(run, []))
                state = engine.grade(run) if replacement else None
                if state is not None:
                    jobs = sorted({slot.job for slot in state.units.values() if slot.job})
                    candidates.append(Retirement(run, repo, head, state.lane, jobs, replacement))
        except (subprocess.SubprocessError, GitAuthRefused):
            continue
        selected.extend(candidates)
    return selected


def _owners(ports: Ports, remaining: list[str]) -> set[str] | None:
    contributions = ports.contributions(remaining)
    if len(contributions) != len(remaining):
        return None
    return {job for contribution in contributions for job in contribution.jobs}


@pass_times.step("replay")
def replay(ports: Ports) -> list[str]:
    from scripts.ci_lab import scheduler as s

    engine = ports.engine

    journal = {run: Retirement(**json.loads(raw)) for run, raw in engine.client.hgetall(RETIRING).items()}
    if not journal:
        return []
    remaining = sorted(engine.client.smembers(s.LIVE) - journal.keys())
    owners = _owners(ports, remaining)
    for run in journal:
        ports.drop(run)
    if owners is None:
        return []
    actions: list[str] = []
    for run, item in sorted(journal.items()):
        shared = sorted(set(item.jobs) & owners)
        exclusive = sorted(set(item.jobs) - owners)
        engine.queue.retain(shared)
        dropped = rerun_rows.dropped(engine.queue, engine.objects, item.head, lambda _: engine.queue.retire(exclusive))
        refused = retired_checks.cancel(engine, run, f"replaced by {item.replacement}", journal)
        ports.forget(run)
        lane = f"{s.LANES}{item.repo}|{item.lane}|{int(Priority.QUEUE)}"
        Change(engine.client, _unlane)(keys=[lane], args=[run])
        engine.client.hdel(RETIRING, run)
        actions.append(
            f"retired {run}: replaced by {item.replacement}, dropped {len(dropped)} pending units, kept {len(shared)} shared jobs"
        )
        actions += refused
    return actions


@pass_times.step("retire merged")
def retire(ports: Ports) -> list[str]:
    actions = replay(ports)
    for item in select(ports):
        ports.engine.client.hset(RETIRING, item.run, json.dumps(asdict(item)))
    return actions + replay(ports)


def _dropped(ports: Ports, run: str, head: str, pending: set[str]) -> set[str]:
    """Drop the pending jobs of a grade that no other live grade holds, with the flake rows they kept, and return
    them; none while the demand of another live grade cannot be read."""
    from scripts.ci_lab import scheduler as s

    engine = ports.engine
    owners = _owners(ports, sorted(engine.client.smembers(s.LIVE) - {run}))
    if owners is None:
        return set()
    own = sorted(pending - owners)
    return set(rerun_rows.dropped(engine.queue, engine.objects, head, lambda _: engine.queue.retire(own)))


def _ended(engine: Scheduler, state: State, dropped: set[str]) -> None:
    for slot in state.units.values():
        if slot.job in dropped:
            slot.outcome = DROPPED
    engine.save(state)


def _beside(ports: Ports, now_ms: int) -> list[str]:
    """End the pending units of every live dev grade that gave the dev place away once it is `LANE_HELD_MS` old."""
    from scripts.ci_lab import scheduler as s

    engine = ports.engine
    actions: list[str] = []
    for run, origin in sorted(ports.origins().items()):
        if origin["tier"] != Priority.PROMOTION or origin["ref"]:
            continue
        if engine.client.get(f"{s.LANES}{origin['repo']}|{s.DEV}|{int(Priority.PROMOTION)}") == run:
            continue
        waiting = engine.queue.members(origin["head"], "pending")
        state = engine.grade(run) if waiting else None
        if state is None or state.lane != s.DEV or state.superseded or now_ms - state.started_ms < LANE_HELD_MS:
            continue
        dropped = _dropped(ports, run, state.head, set(waiting))
        if not dropped:
            continue
        _ended(engine, state, dropped)
        aged = f"live for {LANE_HELD_MS // 60_000} minutes"
        actions.append(f"ended {len(dropped)} pending units of {run}, {aged}: it gave the dev place away")
    return actions


@pass_times.step("overtake")
def overtake(ports: Ports, now_ms: int) -> list[str]:
    """End the pending stats and mutant units of a live dev grade once a newer push to dev waits, and every pending
    unit once that grade is `LANE_HELD_MS` old, so the grade closes on its other units and the push starts. A unit a
    worker runs or another live grade holds stays, and a head a gate run names keeps its units until that age, also
    after it gave the dev place to the head a gate waits for."""
    from scripts.ci_lab import scheduler as s

    engine = ports.engine
    actions: list[str] = []
    for raw in engine.client.hvals(s.WAITING):
        held = json.loads(raw)
        request = held["request"]
        if held["lane"] != s.DEV or request["tier"] != Priority.PROMOTION:
            continue
        run = engine.client.get(f"{s.LANES}{request['repo']}|{s.DEV}|{int(Priority.PROMOTION)}") or ""
        origin = ports.origins().get(run)
        if origin is None or origin["ref"] or origin["head"] == request["head"]:
            continue
        waiting = engine.queue.members(origin["head"], "pending")
        state = engine.grade(run) if waiting else None
        if state is None:
            continue
        old = now_ms - state.started_ms >= LANE_HELD_MS
        if not old and named_heads.named(engine.client, state.repo, state.head):
            continue
        pending = {job for job in waiting if old or job.split(":")[1] in s.MUTATION_KINDS}
        dropped = _dropped(ports, run, state.head, pending) if pending else set[str]()
        if not dropped:
            continue
        _ended(engine, state, dropped)
        ended = f"pending units of {run}, live for {LANE_HELD_MS // 60_000} minutes"
        named = ended if old else f"pending mutation units of {run}"
        actions.append(f"ended {len(dropped)} {named}: {request['head']} waits on dev")
    return [*actions, *_beside(ports, now_ms)]
