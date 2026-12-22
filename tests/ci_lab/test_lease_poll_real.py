"""Throwaway: the lease poll of the real code on records, with and without the leased jobs read together, and on Redis."""

import warnings
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.ci_lab import queue as lab
from scripts.ci_lab.queue_steps import in_turn
from scripts.events.bus import StateConflict
from scripts.inbox.records import Records
from tests.ci_lab import test_lease_poll_speed as speed
from tests.ci_lab.test_lease_poll_lock import WatchQueue
from tests.ci_lab.test_lease_poll_speed import records as records
from tests.ci_lab.test_lease_poll_speed import redis as redis

REAL, ONE_BY_ONE = "records, real code", "records, real code, leased jobs one by one"
RUNS = [(size, name, turn) for turn in (1, 2) for size in (3_200, 4_700) for name in (REAL, ONE_BY_ONE)]


class Turning:
    """The client whose single writes take their turn, as every write of the scheduler does."""

    def __init__(self, client: Any, queues: list[lab.Queue]) -> None:
        self.client, self.queues = client, queues

    def __getattr__(self, name: str) -> Any:
        call = getattr(self.client, name)
        if name not in ("hset", "zadd", "sadd") or not self.queues:
            return call

        def command(*args: Any, **kwargs: Any) -> Any:
            with in_turn(self.client, self.queues[-1].turn):
                return call(*args, **kwargs)

        return command


@pytest.mark.timeout(400)
@pytest.mark.parametrize(("size", "name", "turn"), RUNS)
def test_the_real_poll(records: Any, monkeypatch: pytest.MonkeyPatch, size: int, name: str, turn: int) -> None:
    queues, refused = list[lab.Queue](), list[int]()
    won, lost = list[float](), list[float]()

    class Measured(lab.Queue):
        def __init__(self, client: Any) -> None:
            super().__init__(records)
            queues.append(self)

        def _held(self) -> list[str]:
            return super()._held() if name == REAL else []

        def claim(self, *args: Any, **kwargs: Any) -> bool:
            start = speed.time.monotonic()
            yes = super().claim(*args, **kwargs)
            (won if yes else lost).append(speed.time.monotonic() - start)
            return yes

    commit = Records.commit

    def counted(self: Records, step: Any) -> None:
        try:
            commit(self, step)
        except StateConflict:
            refused.append(1)
            raise

    monkeypatch.setattr(Records, "commit", counted)
    monkeypatch.setattr(speed, "OneReadQueue", Measured)
    client = Turning(records, queues)
    speed.test_eight_workers_poll(SimpleNamespace(getfixturevalue=lambda _: client), size, f"{name}, run {turn}")
    warnings.warn(
        f"CLAIM COST | {name}, run {turn}, {size} pending: won {speed._spread(won)}; lost {speed._spread(lost)};"
        f" commits refused {len(refused)}",
        stacklevel=1,
    )


@pytest.mark.timeout(400)
@pytest.mark.parametrize("size", [3_200, 4_700])
def test_redis_beside_it(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch, size: int) -> None:
    monkeypatch.setattr(speed.lab, "Queue", WatchQueue)
    speed.test_eight_workers_poll(request, size, "redis")
