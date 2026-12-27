from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from threading import Event, Lock

import pytest

from scripts.ci_lab import scheduler
from scripts.ci_lab.checks import Output, PostInvalid, PostRefused
from scripts.github_app import GitAuthRefused
from tests.ci_lab.test_scheduler import HEAD_A, Poster, Run, plan, unit
from tests.ci_lab.test_scheduler import lab as _lab

lab = _lab
pytestmark = pytest.mark.wall_clock


@dataclass
class Closing(Poster):
    together: int = 3
    refusal: Exception | None = None
    refused: str = "gate-0"
    lock: Lock = field(default_factory=Lock)
    released: Event = field(default_factory=Event)
    active: int = 0
    peak: int = 0
    attempts: list[str] = field(default_factory=list)
    seeded: dict[str, int] = field(default_factory=dict)

    def seed(self, head: str, gate: str, run: str, run_id: int, status: str, shadow: bool) -> None:
        with self.lock:
            self.seeded[gate] = run_id

    def post(self, head: str, gate: str, status: str, conclusion: str | None, output: Output, shadow: bool) -> int:
        with self.lock:
            self.active += 1
            self.peak = max(self.peak, self.active)
            self.attempts.append(gate)
            if self.active == self.together:
                self.released.set()
        self.released.wait(10)
        with self.lock:
            self.active -= 1
            if gate == self.refused and self.refusal is not None:
                error, self.refusal = self.refusal, None
                raise error
            self.posts.append((head, gate, status, conclusion, output, shadow))
            return self.seeded[gate]


def opened(lab: Callable[..., Run], gates: int = 2) -> tuple[Run, scheduler.State]:
    run = lab({HEAD_A: plan({f"gate-{number}": (unit(number),) for number in range(gates)})})
    run.push(HEAD_A)
    run.tick(1000)
    state = run.grade(HEAD_A)
    assert len(state.runs) == gates + 1
    return run, state


@pytest.mark.feature("lab-old-grade-close-together")
def test_three_old_grade_checks_close_together_once(lab: Callable[..., Run]) -> None:
    run, state = opened(lab)
    before = state.runs.copy()
    poster = Closing()
    run.lab.poster = poster
    state.superseded = True

    actions = run.engine._post(state, 2000)

    assert actions[-1].startswith(f"attempted 3 check closes of {state.run} in ")
    assert actions[-1].endswith(" s")
    assert poster.peak == 3
    assert Counter(poster.attempts) == Counter(before.keys())
    assert poster.seeded == before == state.runs
    assert all(value == ["completed", "cancelled"] for value in state.posted.values())
    assert run.engine._post(state, 3000) == []
    assert len(poster.posts) == 3


@pytest.mark.feature("lab-old-grade-close-together")
def test_old_grade_closes_have_at_most_four_requests_in_flight(lab: Callable[..., Run]) -> None:
    run, state = opened(lab, gates=8)
    poster = Closing(together=4)
    run.lab.poster = poster
    state.superseded = True

    run.engine._post(state, 2000)

    assert poster.peak == 4
    assert Counter(poster.attempts) == Counter(state.runs.keys())
    assert len(poster.posts) == 9


@pytest.mark.parametrize("error", [PostRefused("held"), GitAuthRefused("held"), OSError("held")])
@pytest.mark.feature("lab-old-grade-close-together")
def test_only_the_refused_old_grade_close_is_retried(lab: Callable[..., Run], error: Exception) -> None:
    run, state = opened(lab)
    poster = Closing(refusal=error)
    run.lab.poster = poster
    state.superseded = True

    run.engine._post(state, 2000)

    assert Counter(poster.attempts) == Counter(state.runs.keys())
    assert state.posted["gate-0"] == ["queued", None]
    assert all(state.posted[gate] == ["completed", "cancelled"] for gate in state.runs if gate != "gate-0")
    assert run.engine._post(state, 2001) == []
    run.engine._post(state, 2000 + scheduler.POST_HOLD_MS)
    assert Counter(poster.attempts) == Counter({**dict.fromkeys(state.runs, 1), "gate-0": 2})
    assert len(poster.posts) == 3
    assert all(value == ["completed", "cancelled"] for value in state.posted.values())


@pytest.mark.feature("lab-old-grade-close-together")
def test_normal_grade_posts_remain_serial(lab: Callable[..., Run]) -> None:
    run, state = opened(lab)
    poster = Closing(together=1)
    run.lab.poster = poster
    for check in state.runs:
        state.posted[check] = ["in_progress", None]

    run.engine._post(state, 2000)

    assert poster.peak == 1
    assert len(poster.posts) == 3


@pytest.mark.feature("lab-old-grade-close-together")
def test_an_invalid_old_grade_close_is_final_without_holding_its_siblings(lab: Callable[..., Run]) -> None:
    run, state = opened(lab)
    poster = Closing(refusal=PostInvalid("invalid"))
    run.lab.poster = poster
    state.superseded = True

    run.engine._post(state, 2000)

    assert "gate-0" in state.refused_checks
    assert len(poster.posts) == 2
    assert run.engine._post(state, 2001) == []
    assert Counter(poster.attempts) == Counter(state.runs.keys())
