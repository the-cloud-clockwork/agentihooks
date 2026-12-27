"""Live check that a restarted scheduler of the installed CI lab reads its new heads before it looks at an old grade and
looks at the old ones in parts, each once, asked over whole passes on records in memory."""

from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from typing import Any, cast

REPO = "https://github.com/example/repo"
LATER_MS = 10_000


def in_parts_after_new_heads() -> bool:
    """Whether two passes over one grade more than a part holds, none of them wanted, each read the new heads first,
    and the first pass leaves the one grade the second takes."""
    from scripts.ci_lab import old_grades, scheduler
    from scripts.ci_lab.objects import LocalObjects
    from scripts.ci_lab.units import Priority, Unit
    from scripts.swarm import fresh_proof

    proof, order = cast(Any, fresh_proof), list[str]()

    def heads() -> list[Any]:
        order.append("new heads")
        return []

    def wanted(repo: str, looked: frozenset[str]) -> frozenset[str]:
        order.append("wanted heads")
        return frozenset()

    inbox = SimpleNamespace(heads=heads, confirm=lambda: None)
    client, tier = proof._lab_client(proof._LabRecords()), int(Priority.PULL_REQUEST)
    with TemporaryDirectory() as folder:
        ports = scheduler.Ports(cast(Any, inbox), *cast(Any, (None, None, frozenset)), wanted=wanted)
        engine = scheduler.Scheduler(client, LocalObjects(Path(folder)), ports, scheduler.Settings(frozenset()))
        for number in range(old_grades.PER_PASS + 1):
            run, head = f"run-{number}", f"{number:040x}"
            [job] = engine.queue.enqueue([Unit("static", f"u{number}", ("lint",), "")], head, {})
            state = scheduler.State(run, REPO, head, "", tier, "feature", "", "", scheduler.Flags(), {}, [])
            state.units = {job: scheduler.Slot("static", f"u{number}", [], job)}
            state.required, state.hold = list(cast(Any, scheduler)._frame_required(tier, "none")), LATER_MS
            client.sadd(scheduler.LIVE, run)
            engine.save(state)
        left: list[int] = []
        for now_ms in (1000, 1001):
            engine.tick(now_ms)
            left.append(len(client.smembers(scheduler.LIVE)))
    return left == [1, 0] and order == ["new heads", "wanted heads"] * 2 and not engine.queue.pending()
