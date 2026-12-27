"""Live check that the installed CI lab ends the open checks of a pull request grade nothing wants any more as cancelled
and leaves its completed check alone, asked of its scheduler over records in memory."""

from types import SimpleNamespace
from typing import Any, cast


class _Posts:
    def __init__(self) -> None:
        self.ended: list[tuple[str, str, str | None]] = []

    def seed(self, *_: Any) -> None:
        return

    def post(self, head: str, gate: str, status: str, conclusion: str | None, *_: Any) -> int:
        self.ended.append((gate, status, conclusion))
        return 1


def ended() -> bool:
    from scripts.ci_lab import scheduler
    from scripts.ci_lab.units import Priority
    from scripts.swarm import fresh_proof

    proof, repo, head = cast(Any, fresh_proof), "https://github.com/example/repo", "a" * 40
    client, posts = proof._lab_client(proof._LabRecords()), _Posts()

    def poster(repo: str) -> _Posts:
        return posts

    def wanted(repo: str, looked: frozenset[str]) -> frozenset[str]:
        return frozenset()

    ports = SimpleNamespace(checks=poster, wanted=wanted)
    engine = scheduler.Scheduler(client, *cast(Any, (None, ports, None)))
    tier = int(Priority.PULL_REQUEST)
    state = scheduler.State("grade", repo, head, "", tier, "feature", "", "", scheduler.Flags(), {}, [])
    state.runs = {"lint": 1, "mutation": 2, scheduler.REQUIRED: 3}
    state.posted = {"lint": ["completed", "success"], "mutation": ["queued", None]}
    state.posted[scheduler.REQUIRED] = ["in_progress", None]
    client.sadd(scheduler.LIVE, state.run)
    engine.save(state)
    sweep = cast(Any, engine)._old
    sweep.begin(lambda: client.smembers(scheduler.LIVE))
    sweep.part()
    cancelled = [(gate, "completed", "cancelled") for gate in ("mutation", scheduler.REQUIRED)]
    return posts.ended == cancelled and engine.grade(state.run) is None
