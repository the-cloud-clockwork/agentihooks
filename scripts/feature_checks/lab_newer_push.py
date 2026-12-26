"""Live checks that the installed CI lab ends the pending mutation units of a dev grade once a newer push to dev waits and
keeps its static unit, and ends every pending unit once that grade is 30 minutes old, asked of its scheduler over
records in memory."""

import json
from typing import Any, cast

HALF_HOUR_MS = 30 * 60_000
MUTATION_ENDED = {"static": "", "stats": "dropped", "mutant": "dropped"}


def ended() -> bool:
    return _outcomes(0) == MUTATION_ENDED


def let_go() -> bool:
    young, old = _outcomes(HALF_HOUR_MS - 1), _outcomes(HALF_HOUR_MS)
    return young == MUTATION_ENDED and old == dict.fromkeys(MUTATION_ENDED, "dropped")


def _outcomes(age_ms: int) -> dict[str, str] | None:
    """Return the outcome each unit of a dev grade of this age has once a newer push waits, none when the queue still
    holds a unit that ended or lost one that did not."""
    from scripts.ci_lab import merged_retirement, scheduler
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
    own = cast(Any, engine)
    ports = merged_retirement.Ports(engine, own._origins, own._dev_reaches, own._contributions, own._drop, own._forget)
    merged_retirement.overtake(ports, started + age_ms)
    after = engine.grade(state.run)
    outcomes = {name: slot.outcome for name, slot in after.units.items()} if after else {}
    kept = [name for unit, name in zip(units, names) if not outcomes.get(unit.kind)]
    return outcomes if engine.queue.pending() == kept else None
