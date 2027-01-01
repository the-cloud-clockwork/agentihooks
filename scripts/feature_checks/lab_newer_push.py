"""Live checks that the installed CI lab ends the pending mutation units of a dev grade once a newer push to dev waits and
keeps its static unit, keeps the mutation units of a head a gate run names, and ends every pending unit once that grade
is four hours old, asked of its scheduler over records in memory."""

import json
from typing import Any, cast

LIMIT_MS = 4 * 60 * 60_000
MUTATION_ENDED = {"static": "", "stats": "dropped", "mutant": "dropped"}


def ended() -> bool:
    return _outcomes(0) == MUTATION_ENDED


def let_go() -> bool:
    young, old = _outcomes(LIMIT_MS - 1), _outcomes(LIMIT_MS)
    return young == MUTATION_ENDED and old == dict.fromkeys(MUTATION_ENDED, "dropped")


def named_kept() -> bool:
    """Whether a head a gate run names keeps its mutation units until its grade is four hours old, and one named after
    its units went is held for a new whole grade while one that has every result is not."""
    young, old = _outcomes(LIMIT_MS - 1, named=True), _outcomes(LIMIT_MS, named=True)
    kept = young == dict.fromkeys(MUTATION_ENDED, "") and old == dict.fromkeys(MUTATION_ENDED, "dropped")
    return kept and _held_again("dropped") and not _held_again("passed")


def _held_again(outcome: str) -> bool:
    """Whether the lab holds a head again once a gate run names it, its whole grade's mutant unit ended this way."""
    from types import SimpleNamespace

    from scripts.ci_lab import named_heads
    from scripts.ci_lab.grade_state import Slot
    from scripts.ci_lab.intake import GradeRequest
    from scripts.ci_lab.units import Priority
    from scripts.swarm import fresh_proof

    proof, repo, head = cast(Any, fresh_proof), "https://github.com/example/repo", "a" * 40
    grade = {"run": "grade", "class": "promotion", "lane": "dev", "conclusion": "success", "superseded": False}
    state = SimpleNamespace(repo=repo, units={"mutant": Slot("mutant", "1", [], outcome=outcome)})
    client = proof._lab_client(proof._LabRecords())
    grades, read = {head: [grade]}, {"grade": state}
    engine = cast(Any, SimpleNamespace(client=client, grades_of=grades.get, grade=read.get))
    push = GradeRequest(repo, head, "", Priority.PROMOTION, "app", False)
    named_heads.hold(engine, push, "dev", 1)
    gate = GradeRequest(repo, head, "", Priority.PULL_REQUEST, "app", False, gate=True)
    return bool(named_heads.hold(engine, gate, f"gate/{head}", 2))


def _outcomes(age_ms: int, named: bool = False) -> dict[str, str] | None:
    """Return the outcome each unit of a dev grade of this age, its head named by a gate run or not, has once a newer
    push waits, none when the queue still holds a unit that ended or lost one that did not."""
    from scripts.ci_lab import merged_retirement, named_heads, scheduler
    from scripts.ci_lab.intake import GradeRequest
    from scripts.ci_lab.units import Priority, Unit
    from scripts.swarm import fresh_proof

    proof, repo, old = cast(Any, fresh_proof), "https://github.com/example/repo", "a" * 40
    client = proof._lab_client(proof._LabRecords())
    engine = scheduler.Scheduler(client, *cast(Any, (None, None, None)))
    started = 1000
    units = [Unit(kind, f"{kind}-v1-1", ("tests/a.py",), "") for kind in ("static", "stats", "mutant")]
    names = engine.queue.enqueue(units, old, {})
    tier = int(Priority.PROMOTION)
    state = scheduler.State("grade", repo, old, "", tier, scheduler.DEV, "", "", scheduler.Flags(), {}, [])
    state.started_ms = started
    state.units = {unit.kind: scheduler.Slot(unit.kind, unit.key, [], name) for unit, name in zip(units, names)}
    client.sadd(scheduler.LIVE, state.run)
    engine.save(state)
    client.set(f"{scheduler.LANES}{repo}|{scheduler.DEV}|{tier}", state.run)
    newer = {"lane": scheduler.DEV, "request": {"repo": repo, "head": "b" * 40, "tier": tier}}
    client.hset(scheduler.WAITING, "newer", json.dumps(newer))
    if named:
        gate = GradeRequest(repo, old, "", Priority.PULL_REQUEST, "app", False, gate=True)
        named_heads.hold(engine, gate, f"gate/{old}", started)
    own = cast(Any, engine)
    ports = merged_retirement.Ports(engine, own._origins, own._dev_reaches, own._contributions, own._drop, own._forget)
    merged_retirement.overtake(ports, started + age_ms)
    after = engine.grade(state.run)
    outcomes = {name: slot.outcome for name, slot in after.units.items()} if after else {}
    kept = [name for unit, name in zip(units, names) if not outcomes.get(unit.kind)]
    return outcomes if engine.queue.pending() == kept else None
