"""Live check that the installed CI lab ends the pending mutation units of a dev grade once a newer push to dev waits and
keeps its static unit, asked of its scheduler over records in memory."""

import json
from typing import Any, cast


def ended() -> bool:
    from scripts.ci_lab import merged_retirement, scheduler
    from scripts.ci_lab.units import Priority, Unit
    from scripts.swarm import fresh_proof

    proof, repo, old = cast(Any, fresh_proof), "https://github.com/example/repo", "a" * 40
    client = proof._lab_client(proof._LabRecords())
    engine = scheduler.Scheduler(client, *cast(Any, (None, None, None)))
    units = [Unit(kind, f"{kind}-v1-1", ("tests/a.py",), "") for kind in ("static", "stats", "mutant")]
    names = engine.queue.enqueue(units, old, {})
    tier = int(Priority.PROMOTION)
    state = scheduler.State("grade", repo, old, "", tier, scheduler.DEV, "", "", scheduler.Flags(), {}, [])
    state.units = {unit.kind: scheduler.Slot(unit.kind, unit.key, [], name) for unit, name in zip(units, names)}
    client.sadd(scheduler.LIVE, state.run)
    engine.save(state)
    client.set(f"{scheduler.LANES}{repo}|{scheduler.DEV}|{tier}", state.run)
    newer = {"lane": scheduler.DEV, "request": {"repo": repo, "head": "b" * 40, "tier": tier}}
    client.hset(scheduler.WAITING, "newer", json.dumps(newer))
    own = cast(Any, engine)
    ports = merged_retirement.Ports(engine, own._origins, own._dev_reaches, own._contributions, own._drop, own._forget)
    merged_retirement.overtake(ports)
    after = engine.grade(state.run)
    outcomes = after and {name: slot.outcome for name, slot in after.units.items()}
    return engine.queue.pending() == names[:1] and outcomes == {"static": "", "stats": "dropped", "mutant": "dropped"}
