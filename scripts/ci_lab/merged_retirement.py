from __future__ import annotations

import json
import subprocess
from collections.abc import Callable
from dataclasses import asdict, dataclass
from typing import TYPE_CHECKING, cast

from scripts.ci_lab import rerun_rows
from scripts.ci_lab.store import PREFIX
from scripts.ci_lab.units import Priority
from scripts.github_app import GitAuthRefused

if TYPE_CHECKING:
    from scripts.ci_lab.scheduler import Scheduler

REPLACEMENTS = f"{PREFIX}merged:replacements"
RETIRING = f"{PREFIX}merged:retiring"
UNLANE = """
if redis.call('GET', KEYS[1]) == ARGV[1] then return redis.call('DEL', KEYS[1]) end
return 0
"""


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
    engine.client.hset(REPLACEMENTS, f"{state.repo}|{state.head}", json.dumps(asdict(proof)))


def replacements(engine: Scheduler, repositories: set[str]) -> list[Replacement]:
    from scripts.ci_lab import scheduler as s

    known = {json.loads(raw)["run"] for raw in engine.client.hgetall(REPLACEMENTS).values()}
    for repo in sorted(repositories):
        run = engine.client.get(f"{s.LANES}{repo}|{s.DEV}|{int(Priority.PROMOTION)}")
        if run is not None and run not in known:
            register(engine, run, s.DEV)
    return [
        Replacement(**json.loads(raw))
        for raw in engine.client.hgetall(REPLACEMENTS).values()
        if json.loads(raw)["repo"] in repositories
    ]


def _replaced(engine: Scheduler, repo: str, head: str, proofs: list[Replacement]) -> str:
    descends = cast(Callable[[str, str, str], bool] | None, getattr(engine.ports.expander, "descends", None))
    if descends is None:
        return ""
    for proof in proofs:
        if proof.repo == repo and proof.head != head and descends(repo, head, proof.head):
            return proof.run
    return ""


def select(engine: Scheduler) -> list[Retirement]:
    origins = engine._origins()
    groups = {run: origin for run, origin in origins.items() if origin["tier"] == Priority.QUEUE and not origin["ref"]}
    proofs = replacements(engine, {origin["repo"] for origin in groups.values()})
    selected: list[Retirement] = []
    for repo in sorted({proof.repo for proof in proofs}):
        try:
            carried = engine.ports.expander.groups(repo)
            candidates = []
            for run, origin in groups.items():
                head = origin["head"]
                if origin["repo"] != repo or head in carried or not engine._dev_reaches(repo, head):
                    continue
                replacement = _replaced(engine, repo, head, proofs)
                state = engine.grade(run) if replacement else None
                if state is not None:
                    jobs = sorted({slot.job for slot in state.units.values() if slot.job})
                    candidates.append(Retirement(run, repo, head, state.lane, jobs, replacement))
        except (subprocess.SubprocessError, GitAuthRefused):
            continue
        selected.extend(candidates)
    return selected


def _owners(engine: Scheduler, remaining: list[str]) -> set[str] | None:
    contributions = engine._contributions(remaining)
    if len(contributions) != len(remaining):
        return None
    return {job for contribution in contributions for job in contribution.jobs}


def replay(engine: Scheduler) -> list[str]:
    from scripts.ci_lab import scheduler as s

    journal = {run: Retirement(**json.loads(raw)) for run, raw in engine.client.hgetall(RETIRING).items()}
    if not journal:
        return []
    remaining = sorted(engine.client.smembers(s.LIVE) - journal.keys())
    owners = _owners(engine, remaining)
    for run in journal:
        engine._drop(run)
    if owners is None:
        return []
    actions = []
    for run, item in sorted(journal.items()):
        shared = sorted(set(item.jobs) & owners)
        exclusive = sorted(set(item.jobs) - owners)
        engine.queue.retain(shared)
        dropped = rerun_rows.dropped(engine.queue, engine.objects, item.head, lambda _: engine.queue.retire(exclusive))
        engine._forget(run)
        lane = f"{s.LANES}{item.repo}|{item.lane}|{int(Priority.QUEUE)}"
        engine.client.register_script(UNLANE)(keys=[lane], args=[run])
        engine.client.hdel(RETIRING, run)
        actions.append(
            f"retired {run}: replaced by {item.replacement}, dropped {len(dropped)} pending units, kept {len(shared)} shared jobs"
        )
    return actions


def retire(engine: Scheduler) -> list[str]:
    actions = replay(engine)
    for item in select(engine):
        engine.client.hset(RETIRING, item.run, json.dumps(asdict(item)))
    return actions + replay(engine)
