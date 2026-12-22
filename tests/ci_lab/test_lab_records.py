"""The lab's state in its own bucket of NATS records, which the hub makes and the lab's setting opens."""

import json
from collections.abc import Iterator
from typing import Any, cast

import pytest
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import NoPermissionError

from scripts.ci_lab import lab_records, queue
from scripts.ci_lab.lab_records import MOST_BYTES, SWITCH
from scripts.events import factory, nats, record_names
from scripts.events.bus import Bus
from scripts.events.config import BusConfig
from scripts.hive import nats_grant
from scripts.hub import registry, runner
from scripts.inbox import record_sweep
from scripts.inbox.record_client import GATE, ON_RECORDS, ON_REDIS, StoreClient
from scripts.inbox.record_store import Answering
from tests.ci_lab.test_queue import found, unit
from tests.hive.test_nats_grant import (
    _signed,  # pyright: ignore[reportPrivateUsage]
    _user_creds,  # pyright: ignore[reportPrivateUsage]
)
from tests.hive.test_nats_grant import signer as signer

BUCKET = record_names.LAB_BUCKET
LAB = {"pub": {"allow": record_names.lab_publish()}, "sub": {"allow": ["_INBOX.>"]}}


@pytest.fixture
def owner(signer: nats_grant.Signer) -> Iterator[Any]:
    bus = nats.open_bus(BusConfig(backend="nats", url=signer.url, credentials=_user_creds(signer.account, "owner")))
    try:
        yield bus
    finally:
        bus.close()


@pytest.fixture
def hub(signer: nats_grant.Signer, owner: Any) -> Iterator[Any]:
    credentials = _signed(signer, "hub", nats_grant.controller_claims())
    bus = nats.open_bus(BusConfig(backend="nats", url=signer.url, credentials=credentials, provision=False))
    try:
        yield bus
    finally:
        bus.close()


@pytest.fixture
def environ(signer: nats_grant.Signer, owner: Any, monkeypatch: pytest.MonkeyPatch) -> Iterator[dict[str, str]]:
    """The lab's settings under its own login; every bus the lab opens is closed at the end."""
    opened: list[Any] = []
    open_bus = factory.open_bus

    def noted(config: BusConfig) -> Any:
        opened.append(open_bus(config))
        return opened[-1]

    monkeypatch.setattr(factory, "open_bus", noted)
    yield {
        SWITCH: "true",
        "AGENTIHOOKS_BUS": "nats",
        "AGENTIHOOKS_BUS_URL": signer.url,
        "AGENTIHOOKS_BUS_CREDENTIALS": _signed(signer, "lab", {**nats_grant.user_claims(), **LAB}),
    }
    for bus in opened:
        bus.close()


def _config(bus: Any) -> Any:
    return bus._loop.run(bus._js.stream_info(f"KV_{BUCKET}")).config


@pytest.mark.feature("lab-state-on-records")
@pytest.mark.parametrize("setting", [{}, {SWITCH: ""}, {SWITCH: "false"}, {SWITCH: "True"}, {SWITCH: "1"}])
def test_without_the_setting_the_lab_stays_on_redis_and_the_hub_makes_no_bucket(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], setting: dict[str, str]
) -> None:
    import redis

    asked: list[tuple[str, dict[str, Any]]] = []

    def from_url(url: str, **options: Any) -> str:
        asked.append((url, options))
        return "redis"

    def refused(_: BusConfig) -> None:
        raise AssertionError("the bus was opened")

    monkeypatch.setattr(redis.Redis, "from_url", from_url)
    monkeypatch.setattr(factory, "open_bus", refused)
    assert lab_records.opened(setting, "redis://lab") == "redis"
    assert asked == [("redis://lab", {"decode_responses": True})]
    lab_records.provision(cast(Bus, None), setting)
    assert capsys.readouterr().err == ""


@pytest.mark.feature("lab-state-on-records")
def test_the_hub_makes_the_bucket_once_and_the_lab_keeps_its_queue_there_under_its_own_login(
    environ: dict[str, str], owner: Any, hub: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    lab_records.provision(hub, environ)
    first = _config(owner)
    assert (first.max_bytes, first.max_msgs_per_subject, first.num_replicas) == (MOST_BYTES, 1, 1)

    client = lab_records.opened(environ, "redis://never-asked")
    jobs = queue.Queue(client)
    names = jobs.enqueue([unit(f"u{number:03}") for number in range(500)], "head", {})
    client.hset("agentihooks-ci:grade:run", mapping={f"f{number}": "x" * 900 for number in range(2_000)})
    assert jobs.claim(found(jobs, names[0]), "w", "tok", 100, 50)

    lab_records.provision(hub, environ)
    assert _config(owner).as_dict() == first.as_dict()
    assert jobs.pending() == names[1:]
    assert capsys.readouterr().err == ""

    client.delete("agentihooks-ci:grade:run")
    monkeypatch.setattr(record_sweep, "UNNAMED_MS", -1)
    swept = record_sweep.Sweeper(Answering(hub, BUCKET)).sweep()
    assert swept is not None and not swept.more
    held = Answering(owner, BUCKET).names(record_names.PARTS)
    assert not [name for name in held if ".grade." in name]
    assert jobs.pending() == names[1:]
    assert found(jobs, names[0]).worker == "w"


@pytest.mark.feature("lab-state-on-records")
def test_the_lab_may_not_write_its_gate_nor_the_hub_the_labs_keys(
    environ: dict[str, str], owner: Any, hub: Any
) -> None:
    lab_records.provision(hub, environ)
    client = lab_records.opened(environ, "")
    with pytest.raises(NoPermissionError):
        client.store.records.run(lambda step: step.put(GATE, ON_REDIS.encode()))
    with pytest.raises(NoPermissionError):
        StoreClient(None, lambda: Answering(hub, BUCKET)).set("agentihooks-ci:lane:a", "run")
    assert Answering(owner, BUCKET).get(GATE).value == ON_RECORDS.encode()
    assert client.keys("agentihooks-ci:*") == []


@pytest.mark.feature("lab-state-on-records")
def test_the_lab_refuses_to_start_without_its_bucket_or_with_a_gate_that_does_not_name_it(
    environ: dict[str, str], owner: Any, hub: Any
) -> None:
    lab_records.provision(hub, {})
    assert f"KV_{BUCKET}" not in [info.config.name for info in owner._loop.run(owner._js.streams_info())]
    with pytest.raises(RedisConnectionError):
        lab_records.opened(environ, "redis://never-asked")
    records = Answering(owner, BUCKET)
    records.provision(max_bytes=MOST_BYTES)
    with pytest.raises(RedisConnectionError, match=f"the gate of {BUCKET} does not say"):
        lab_records.opened(environ, "redis://never-asked")
    records.run(lambda step: step.put(GATE, ON_REDIS.encode()))
    lab_records.provision(hub, environ)
    assert records.get(GATE).value == ON_REDIS.encode()
    with pytest.raises(RedisConnectionError, match=f"the gate of {BUCKET} does not say"):
        lab_records.opened(environ, "redis://never-asked")


@pytest.mark.feature("lab-state-on-records")
@pytest.mark.parametrize("setting", ["true", "false", None])
def test_a_hub_start_asks_for_the_labs_bucket_only_with_the_setting_and_names_one_it_cannot_make(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], setting: str | None
) -> None:
    passes: list[object] = []

    def once(hub: runner.HubRunner) -> dict[str, list[str]]:
        passes.append(hub)
        return {}

    monkeypatch.setattr(runner.registry, "configured", lambda bus, source=None: registry.Registry([]))
    monkeypatch.setattr(runner.HubRunner, "run_once", once)
    monkeypatch.setenv("AGENTIHOOKS_BUS", "memory")
    monkeypatch.setenv("AGENTIHOOKS_DEPLOYMENT", "local")
    monkeypatch.delenv(SWITCH, raising=False)
    if setting is not None:
        monkeypatch.setenv(SWITCH, setting)
    monkeypatch.delenv("LEDGER_URL", raising=False)
    assert runner.main(["run", "--once"]) == 0
    assert len(passes) == 1
    asked = f"hub: the lab bucket {BUCKET} is not there (" in capsys.readouterr().err
    assert asked is (setting == "true")


@pytest.mark.feature("lab-state-on-records")
def test_a_key_of_the_lab_belongs_in_its_bucket_and_only_the_lab_and_the_hub_reach_it() -> None:
    assert record_names.bucket_of("agentihooks-ci:queue:pending") == BUCKET
    assert record_names.bucket_of("agentihooks:swarm:rig:agents") == record_names.BUCKET
    assert record_names.covering("agentihooks-ci:grade:*") == [
        f"$KV.{BUCKET}.{kind}.agentihooks-ci.grade.>" for kind in "kp"
    ]
    for state_admin in (False, True):
        member = nats_grant.member_claims("user", ("rig",), member="m1", master=True, state_admin=state_admin)
        assert BUCKET not in json.dumps(member)
    assert BUCKET not in json.dumps(nats_grant.hive_join_claims("user"))
