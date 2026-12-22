import asyncio
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from nats.js import JetStreamContext
from nats.js.api import StreamConfig
from nats.js.errors import APIError, BadRequestError

from scripts.events import nats, nats_replicas, state_copy
from scripts.events.config import BusConfig

from . import nats_server

pytestmark = pytest.mark.unit


@pytest.fixture
def url(tmp_path: Path) -> Iterator[str]:
    with nats_server.running(tmp_path / "jetstream") as found:
        yield found


def _changed(url: str, bucket: str, **settings: Any) -> None:
    bus = nats.open_bus(BusConfig(backend="nats", url=url))
    try:
        bus.state(bucket, fleet=True).create("kept", b"value")
        js, run = bus._js, bus._loop.run  # pyright: ignore[reportPrivateUsage]
        info: Any = run(js.stream_info(f"KV_{bucket}"))
        run(js.update_stream(config=replace(info.config, **settings)))
    finally:
        bus.close()


@pytest.mark.feature("state-buckets-sealed")
@pytest.mark.parametrize("bucket", ["hives", "hive-credentials"])
def test_a_provisioning_bus_opens_a_bucket_that_refuses_rollups_and_leaves_it_so(url: str, bucket: str) -> None:
    _changed(url, bucket, allow_rollup_hdrs=False)

    bus = nats.open_bus(BusConfig(backend="nats", url=url))
    try:
        store = bus.state(bucket, fleet=True)
        entry = store.get("kept")
        assert entry is not None and entry.value == b"value"
        store.update("kept", b"newer", entry.revision)
        info: Any = bus._loop.run(bus._js.stream_info(f"KV_{bucket}"))  # pyright: ignore[reportPrivateUsage]
        assert not info.config.allow_rollup_hdrs
    finally:
        bus.close()


@pytest.mark.feature("state-buckets-sealed")
def test_a_bucket_that_differs_in_more_than_rollups_is_still_refused(url: str) -> None:
    _changed(url, "hives", allow_rollup_hdrs=False, max_msgs_per_subject=5)

    bus = nats.open_bus(BusConfig(backend="nats", url=url))
    try:
        with pytest.raises(BadRequestError, match="different configuration"):
            bus.state("hives", fleet=True)
    finally:
        bus.close()


BUCKETS = ("hives", "names", "hub-github", "hub-timers")


def _old_buckets(url: str) -> None:
    bus = nats.open_bus(BusConfig(backend="nats", url=url))
    try:
        js, run = bus._js, bus._loop.run  # pyright: ignore[reportPrivateUsage]
        for bucket in BUCKETS:
            history = nats.STATE_LIMITS.get(bucket, {"history": nats.KV_HISTORY})["history"]
            made: Any = run(js.create_key_value(bucket=bucket, history=history))
            for number in range(3):
                run(made.put(f"key.{number}", b"value"))
    finally:
        bus.close()


def _settings(bus: nats.NatsBus) -> dict[str, tuple[bool, int]]:
    found: Any = bus._loop.run(bus._js.streams_info())  # pyright: ignore[reportPrivateUsage]
    return {
        info.config.name: (bool(info.config.allow_rollup_hdrs), info.state.messages)
        for info in found
        if info.config.name.startswith("KV_")
    }


@pytest.mark.feature("state-buckets-sealed")
def test_a_process_that_provisions_seals_every_bucket_before_any_is_opened_and_keeps_every_key(url: str) -> None:
    _old_buckets(url)

    bus = nats.open_bus(BusConfig(backend="nats", url=url))
    try:
        assert _settings(bus) == {f"KV_{bucket}": (False, 3) for bucket in BUCKETS}
        for bucket in (*BUCKETS, "routing"):
            store = bus.state(bucket, fleet=True)
            store.create("key.new", b"new")
            for scope in ("all", "sub"):
                write = bus._js.publish(  # pyright: ignore[reportPrivateUsage]
                    f"$KV.{bucket}.key.new", b"gone", headers={"Nats-Rollup": scope}
                )
                with pytest.raises(APIError, match="rollup not permitted"):
                    bus._loop.run(write)  # pyright: ignore[reportPrivateUsage]
        wanted = {f"KV_{bucket}": (False, 4) for bucket in BUCKETS} | {"KV_routing": (False, 1)}
        assert _settings(bus) == wanted
    finally:
        bus.close()


@pytest.mark.feature("state-buckets-sealed")
@pytest.mark.parametrize("failing", ["update_stream", "streams_info"])
def test_a_seal_that_fails_is_named_and_the_process_starts_and_opens_its_bucket(
    url: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], failing: str
) -> None:
    _old_buckets(url)

    async def refused(*_: Any, **__: Any) -> Any:
        raise BadRequestError(code=400, err_code=10052, description="refused")

    monkeypatch.setattr(JetStreamContext, failing, refused)
    bus = nats.open_bus(BusConfig(backend="nats", url=url))
    try:
        entry = bus.state("hives", fleet=True).get("key.0")
        assert entry is not None and entry.value == b"value"
    finally:
        bus.close()
    said = capsys.readouterr().err
    if failing == "update_stream":
        assert all(f"nats: KV_{bucket} still accepts rollups (BadRequestError)\n" in said for bucket in BUCKETS)
    else:
        assert "nats: not every bucket was checked for rollups (BadRequestError)\n" in said


@pytest.mark.feature("state-buckets-sealed")
def test_a_seal_that_hangs_gives_up_and_the_process_starts(
    url: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    async def hangs(*_: Any, **__: Any) -> Any:
        await asyncio.Event().wait()

    monkeypatch.setattr(nats_replicas, "SEAL_S", 0.05)
    monkeypatch.setattr(JetStreamContext, "streams_info", hangs)
    nats.open_bus(BusConfig(backend="nats", url=url)).close()

    assert "nats: not every bucket was checked for rollups (TimeoutError)\n" in capsys.readouterr().err


@pytest.mark.feature("state-buckets-sealed")
def test_a_seal_keeps_a_change_made_after_the_listing() -> None:
    def held(replicas: int) -> SimpleNamespace:
        return SimpleNamespace(config=StreamConfig(name="KV_hives", num_replicas=replicas, allow_rollup_hdrs=True))

    js: Any = SimpleNamespace(
        streams_info=AsyncMock(side_effect=[[held(1)], []]),
        stream_info=AsyncMock(return_value=held(3)),
        update_stream=AsyncMock(),
    )
    asyncio.run(nats_replicas.seal_all(js))
    js.stream_info.assert_awaited_once_with("KV_hives")
    [update] = js.update_stream.await_args_list
    config = update.kwargs["config"]
    assert (config.name, config.num_replicas, config.allow_rollup_hdrs) == ("KV_hives", 3, False)


@pytest.mark.feature("state-buckets-sealed")
def test_verify_names_each_bucket_that_accepts_rollups(url: str, capsys: pytest.CaptureFixture[str]) -> None:
    _old_buckets(url)
    target = state_copy.NatsTarget(BusConfig(backend="nats", url=url))
    try:
        assert state_copy.rollups(target) == 1
        named = ", ".join(sorted(BUCKETS))
        assert capsys.readouterr().out == f"rollups: 4 buckets accept them: {named}\n"
        nats.open_bus(BusConfig(backend="nats", url=url)).close()
        assert state_copy.rollups(target) == 0
        assert capsys.readouterr().out == "rollups: 0 buckets accept them\n"
    finally:
        target.close()
