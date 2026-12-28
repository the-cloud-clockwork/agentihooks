"""When the play reads a stream back after one host returned: only once the stream takes a record again."""

import asyncio
import json
from types import SimpleNamespace
from typing import Any

import pytest
from nats.js.errors import NotFoundError, ServiceUnavailableError

from tests.chaos import power


class Returning:
    """Servers after one host came back: every stream names its leader at once, and a stream whose copies choose
    their leader anew refuses its first asks."""

    def __init__(self, refusals: dict[str, int]) -> None:
        self.left, self.held, self.last = dict(refusals), dict[str, tuple[int, bytes]](), 0

    def jetstream(self, timeout: float | None = None) -> "Returning":
        return self

    def refuse(self, subject: str) -> None:
        bucket = subject.split(".")[1]
        if self.left.get(bucket, 0) > 0:
            self.left[bucket] -= 1
            raise ServiceUnavailableError

    async def publish(self, subject: str, payload: bytes, timeout: float | None = None) -> SimpleNamespace:
        self.refuse(subject)
        self.last += 1
        self.held[subject] = (self.last, payload)
        return SimpleNamespace(seq=self.last)

    async def get_last_msg(self, stream: str, subject: str) -> SimpleNamespace:
        self.refuse(subject)
        if subject == power.GATE:
            return SimpleNamespace(seq=1, data=power.OPEN, headers=None)
        if subject not in self.held:
            raise NotFoundError
        seq, data = self.held[subject]
        return SimpleNamespace(seq=seq, data=data, headers=None)

    async def request(self, subject: str, body: bytes, timeout: float | None = None) -> SimpleNamespace:
        said: dict[str, Any] = {"cluster": {"leader": power.SERVERS[3], "replicas": []}, "state": {"messages": 0}}
        return SimpleNamespace(data=json.dumps(said).encode())


@pytest.mark.feature("records-outlast-one-host")
def test_a_stream_whose_copies_choose_their_leader_anew_is_read_once_it_takes_a_record_again() -> None:
    client: Any = Returning({power.BESIDE: 3})
    owed: dict[str, dict[str, dict[str, int]]] = {bucket: {} for bucket in power.STORES}

    found = asyncio.run(power.came_back(client, owed, 30.0, power.SCENES["fast-anton-lost"]))

    assert [(one["takes"], one["revived"]) for name, one in found.items() if name.startswith("KV_")] == [(True, [])] * 3


@pytest.mark.feature("records-outlast-one-host")
def test_a_stream_that_never_takes_a_record_again_is_read_when_the_time_is_over_and_told_as_it_is() -> None:
    client: Any = Returning({power.BESIDE: 1_000_000})
    owed: dict[str, dict[str, dict[str, int]]] = {bucket: {} for bucket in power.STORES}

    found = asyncio.run(power.came_back(client, owed, 1.0, power.SCENES["fast-anton-lost"]))

    beside = found[power.stream(power.BESIDE)]
    assert not beside["takes"] and beside["revived"] == ["gone.0: ServiceUnavailableError, the rest was not read"]
