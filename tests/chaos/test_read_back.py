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
    their leader anew refuses its first asks. `later` names, for a store, which of its reads is refused once, as a
    lead that is handed over refuses one."""

    def __init__(self, refusals: dict[str, int], later: dict[str, int] | None = None) -> None:
        self.left, self.held, self.last = dict(refusals), dict[str, tuple[int, bytes]](), 0
        self.later, self.reads = dict(later or {}), dict[str, int]()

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
        bucket = subject.split(".")[1]
        self.reads[bucket] = self.reads.get(bucket, 0) + 1
        if self.later.get(bucket) == self.reads[bucket]:
            raise ServiceUnavailableError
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
def test_a_stream_that_never_takes_a_record_again_is_read_when_the_time_is_over_and_told_as_it_is(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(power, "READ_S", 0.5)
    client: Any = Returning({power.BESIDE: 1_000_000})
    owed: dict[str, dict[str, dict[str, int]]] = {bucket: {} for bucket in power.STORES}

    found = asyncio.run(power.came_back(client, owed, 1.0, power.SCENES["fast-anton-lost"]))

    beside = found[power.stream(power.BESIDE)]
    assert not beside["takes"] and beside["revived"] == ["gone.0: ServiceUnavailableError, the rest was not read"]


@pytest.mark.feature("records-outlast-one-host")
def test_a_read_that_is_refused_once_while_a_lead_is_handed_over_is_asked_again_and_counts_as_no_loss() -> None:
    client: Any = Returning({}, later={power.BUCKET: 40, power.BESIDE: 7})
    owed: dict[str, dict[str, dict[str, int]]] = {bucket: {} for bucket in power.STORES}

    found = asyncio.run(power.came_back(client, owed, 30.0, power.SCENES["fast-anton-lost"]))

    assert [(one["takes"], one["revived"]) for name, one in found.items() if name.startswith("KV_")] == [(True, [])] * 3


class Counting:
    """A stream that takes every record."""

    def __init__(self) -> None:
        self.taken = 0

    async def publish(self, subject: str, payload: bytes, timeout: float | None = None) -> None:
        self.taken += 1
        await asyncio.sleep(0)


@pytest.mark.feature("keeper-waits-until-a-copy-is-let-go")
def test_a_store_takes_its_records_at_a_set_pace_once_an_older_copy_stands() -> None:
    """The keeper writes back every record of a history that the older copy lacks, so the play gives that store a
    pace and not as many records as a runner can write in the last seconds; it is still written at the cut."""

    async def written_for(seconds: float, written: power.Written) -> int:
        js: Any = Counting()
        writer = asyncio.create_task(power.write(js, power.BESIDE, 0, written))
        await asyncio.sleep(seconds)
        writer.cancel()
        return js.taken

    paced = asyncio.run(written_for(0.5, power.Written(pause_s=0.05)))

    assert 3 <= paced <= 11
    assert asyncio.run(written_for(0.5, power.Written())) > 50
