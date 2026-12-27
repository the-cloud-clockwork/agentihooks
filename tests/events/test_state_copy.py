import asyncio
import base64
import os
import re
import secrets
from collections.abc import Awaitable, Callable, Iterator
from pathlib import Path
from typing import Any

import nats as nats_py
import pytest
from nats import errors as nats_errors

from scripts import cli_delegates
from scripts.events import nats, state, state_copy
from scripts.events.config import CREDENTIALS_ENV, BusConfig
from scripts.events.redis_state import RedisStateStore
from scripts.hive import auth
from scripts.swarm import name_state, naming, store

from . import nats_server

pytestmark = pytest.mark.unit

PAGED = os.urandom(1_500_000)
COPIED: list[str] = [bucket for bucket in state.FLEET_BUCKETS if bucket != "hive-credentials"]


@pytest.fixture
def url(tmp_path: Path) -> Iterator[str]:
    with nats_server.running(tmp_path / "jetstream") as found:
        yield found


@pytest.fixture
def target(url: str) -> Iterator[state_copy.NatsTarget]:
    opened = state_copy.NatsTarget(BusConfig(backend="nats", url=url))
    yield opened
    opened.close()


@pytest.fixture
def redis() -> Any:
    from tests.store_double import StoreDouble

    return StoreDouble()


def _seed(redis: Any) -> None:
    RedisStateStore(redis, "routing").create("settings", b'{"dummy": 1}')
    RedisStateStore(redis, "names").create("name." + "a" * 64, b'"dummy"')
    RedisStateStore(redis, "operator-words").create("names", b'["dummy"]')
    RedisStateStore(redis, "metrics-interval").create("rig", b"1000")
    RedisStateStore(redis, "fleet-checkpoint").create("rig", PAGED)
    RedisStateStore(redis, "hive-alpha").create("alpha", b'{"id": "alpha"}')
    RedisStateStore(redis, "hive-_index").create("_index", b'["alpha"]')
    credentials = RedisStateStore(redis, "credentials", auth.PREFIX)
    credentials.create("member.0123456789abcdef", b'{"dummy": true}')
    credentials.create("holder.0123456789abcdef", PAGED)


def _streams(url: str) -> dict[str, int]:
    async def read() -> dict[str, int]:
        client = await nats_py.connect(url)
        try:
            return {info.config.name or "": info.state.last_seq for info in await client.jetstream().streams_info()}
        finally:
            await client.close()

    return asyncio.run(read())


def _bus_value(url: str, bucket: str, key: str) -> bytes | None:
    bus = nats.open_bus(BusConfig(backend="nats", url=url, provision=False))
    try:
        entry = bus.state(bucket, fleet=True).get(key)
        return None if entry is None else entry.value
    finally:
        bus.close()


@pytest.mark.feature("fleet-state-copy")
def test_the_dry_count_reports_keys_bytes_mapped_names_and_room_and_writes_nothing(
    redis: Any, target: state_copy.NatsTarget, url: str, capsys: pytest.CaptureFixture[str]
) -> None:
    _seed(redis)
    RedisStateStore(redis, "hive-odd.").create("odd.", b'{"id": "odd."}')

    assert state_copy.run(["hives", "hive-credentials"], "count", redis, target, {}) == 0

    hives, credentials = capsys.readouterr().out.splitlines()
    assert hives.startswith("hives: redis keys 3, bytes 38, mapped names 1, ttl ms 0; nats bucket absent, keys 0")
    assert "to write 3 keys, 38 bytes" in hives
    assert hives.endswith("free unlimited, fits yes")
    assert f"to write 2 keys, {len(PAGED) + 15} bytes; stream used 0 limit {1 << 28}" in credentials
    assert f"free {1 << 28}, fits yes" in credentials
    assert _streams(url) == {}


@pytest.mark.feature("fleet-state-copy")
def test_apply_copies_every_store_and_a_rerun_writes_nothing(
    redis: Any, target: state_copy.NatsTarget, url: str, capsys: pytest.CaptureFixture[str]
) -> None:
    _seed(redis)
    before = redis.hgetall(RedisStateStore(redis, "routing").watch_key)

    assert state_copy.run(COPIED, "apply", redis, target, {}) == 0

    lines = capsys.readouterr().out.splitlines()
    assert "routing: wrote 1 of 1 keys, 0 unchanged, 0 only in nats kept" in lines
    assert "hives: wrote 2 of 2 keys, 0 unchanged, 0 only in nats kept" in lines
    assert _bus_value(url, "fleet-checkpoint", "rig") == PAGED
    assert _bus_value(url, "names", "name." + "a" * 64) == b'"dummy"'
    assert redis.hgetall(RedisStateStore(redis, "routing").watch_key) == before
    written = _streams(url)
    assert sorted(written) == sorted(f"KV_{bucket}" for bucket in COPIED)

    assert state_copy.run(COPIED, "apply", redis, target, {}) == 0
    assert state_copy.run(COPIED, "count", redis, target, {}) == 0

    assert "routing: wrote 0 of 1 keys, 1 unchanged, 0 only in nats kept" in capsys.readouterr().out
    assert _streams(url) == written
    routing = RedisStateStore(redis, "routing")
    routing.update("settings", b'{"dummy": 2}', 1)
    assert state_copy.run(["routing"], "apply", redis, target, {}) == 0
    assert capsys.readouterr().out == "routing: wrote 1 of 1 keys, 0 unchanged, 0 only in nats kept\n"
    assert _bus_value(url, "routing", "settings") == b'{"dummy": 2}'


@pytest.mark.feature("fleet-state-copy")
def test_verify_compares_digests_and_counts_every_gap_without_printing_values(
    redis: Any, target: state_copy.NatsTarget, url: str, capsys: pytest.CaptureFixture[str]
) -> None:
    _seed(redis)
    state_copy.run(["routing", "names", "hives"], "apply", redis, target, {})
    capsys.readouterr()

    assert state_copy.run(["routing", "names", "hives"], "verify", redis, target, {}) == 0
    assert "hives: same; redis keys 2, nats keys 2, missing 0, only in nats 0, differing 0" in (capsys.readouterr().out)

    routing = RedisStateStore(redis, "routing")
    routing.update("settings", b'{"changed": "dummy"}', 1)
    RedisStateStore(redis, "names").create("name." + "b" * 64, b'"dummy"')
    target.write("names", "name." + "c" * 64, b'"dummy"')

    assert state_copy.run(["routing", "names"], "verify", redis, target, {}) == 1

    out = capsys.readouterr().out
    assert out.splitlines() == [
        "routing: differs; redis keys 1, nats keys 1, missing 0, only in nats 0, differing 1",
        "names: differs; redis keys 2, nats keys 2, missing 1, only in nats 1, differing 0",
    ]
    for shown in ("dummy", base64.b64encode(b'"dummy"').decode(), b'"dummy"'.hex()):
        assert shown not in out


@pytest.mark.feature("fleet-state-copy")
@pytest.mark.parametrize(
    ("environ", "reason"),
    [
        ({state.BUS_BUCKETS_ENV: "routing"}, f"routing: its switch is on ({state.BUS_BUCKETS_ENV} lists it)"),
        ({state.BACKEND_ENV: "bus"}, f"routing: {state.BACKEND_ENV}=bus puts every state store on the bus"),
        (
            {state.BUS_BUCKETS_ENV: "routing,fencing"},
            f"{state.BUS_BUCKETS_ENV} cannot list fencing; those buckets stay on Redis",
        ),
    ],
)
def test_a_store_whose_switch_is_on_is_refused_with_its_reason(
    redis: Any,
    target: state_copy.NatsTarget,
    url: str,
    capsys: pytest.CaptureFixture[str],
    environ: dict[str, str],
    reason: str,
) -> None:
    _seed(redis)

    for mode in ("count", "apply", "verify"):
        assert state_copy.run(["routing"], mode, redis, target, environ) == 2
        assert f"state-copy: refused {reason}" in capsys.readouterr().err
    assert _streams(url) == {}


@pytest.mark.feature("fleet-state-copy")
def test_the_command_is_delegated_and_refuses_a_bus_that_is_not_nats(
    redis: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    assert cli_delegates.delegated_cli(["state-copy", "all"]) is state_copy.main
    monkeypatch.setattr(store, "redis_client", lambda: redis)
    monkeypatch.setenv("AGENTIHOOKS_BUS", "memory")

    assert state_copy.main(["routing", "--apply"]) == 2

    assert "state-copy: AGENTIHOOKS_BUS is 'memory'; the copy needs the nats bus" in capsys.readouterr().err


@pytest.mark.feature("fleet-state-copy")
@pytest.mark.parametrize("key", ["odd.", "a..b", ".lead", "colon:key", "spa ce", "_mapped-x", "_chunks.y", "ünï", ""])
def test_a_name_nats_refuses_maps_to_a_valid_key_that_maps_back(key: str) -> None:
    name = state_copy.nats_key(key)

    assert name.startswith(state_copy.MAPPED)
    assert state_copy.NATS_KEY.fullmatch(name)
    assert state_copy.redis_key(name) == key


@pytest.mark.feature("fleet-state-copy")
@pytest.mark.parametrize("key", ["settings", "member.0123456789abcdef", "_index", "removed-machines", "a/b=c_d-e.f"])
def test_a_name_nats_accepts_is_copied_unchanged(key: str) -> None:
    assert state_copy.nats_key(key) == key
    assert state_copy.redis_key(key) == key


@pytest.mark.feature("fleet-state-copy")
def test_a_store_with_a_redis_expiry_is_refused_rather_than_copied_without_it(
    redis: Any, target: state_copy.NatsTarget, url: str, capsys: pytest.CaptureFixture[str]
) -> None:
    routing = RedisStateStore(redis, "routing")
    routing.create("settings", b"{}")
    redis.pexpire(routing.watch_key, 60_000)

    assert state_copy.run(["routing"], "count", redis, target, {}) == 0
    shown = re.search(r"ttl ms (\d+);", capsys.readouterr().out)
    assert shown is not None and 0 < int(shown[1]) <= 60_000
    assert state_copy.run(["routing"], "apply", redis, target, {}) == 2

    assert "routing: its Redis store expires in" in capsys.readouterr().err
    assert _streams(url) == {}


@pytest.mark.feature("fleet-state-copy")
def test_hive_records_of_every_redis_store_land_in_one_bucket_and_a_shared_key_is_refused(
    redis: Any, target: state_copy.NatsTarget, url: str, capsys: pytest.CaptureFixture[str]
) -> None:
    RedisStateStore(redis, "hive-alpha").create("alpha", b"{}")
    RedisStateStore(redis, "hive-beta").create("beta", b"{}")
    RedisStateStore(redis, "hive-machines").create("removed-machines", b"{}")
    RedisStateStore(redis, "presence").create("gamma", b"{}")

    assert state_copy.run(["hives"], "apply", redis, target, {}) == 0
    assert capsys.readouterr().out == "hives: wrote 3 of 3 keys, 0 unchanged, 0 only in nats kept\n"
    assert _bus_value(url, "hives", "removed-machines") == b"{}"
    assert _bus_value(url, "hives", "gamma") is None

    RedisStateStore(redis, "hive-gamma").create("alpha", b"{}")

    assert state_copy.run(["hives"], "apply", redis, target, {}) == 2
    hashes = state_copy.redis_hashes(redis, "hives")
    assert f"hives: key 'alpha' is held by both {hashes[0]} and {hashes[2]}" in capsys.readouterr().err


@pytest.mark.feature("fleet-state-copy")
def test_apply_refuses_a_store_holding_a_name_nats_refuses_and_writes_nothing(
    redis: Any, target: state_copy.NatsTarget, url: str, capsys: pytest.CaptureFixture[str]
) -> None:
    RedisStateStore(redis, "hive-alpha").create("alpha", b"{}")
    RedisStateStore(redis, "hive-odd.").create("odd.", b"{}")

    assert state_copy.run(["hives"], "apply", redis, target, {}) == 2

    assert "hives: 1 keys have names NATS refuses and its bus readers ask for the raw name" in capsys.readouterr().err
    assert _streams(url) == {}


ACCOUNT_INFO = "$JS.API.INFO"
ROUTING_INFO = "$JS.API.STREAM.INFO.KV_routing"
MODES = pytest.mark.parametrize("mode", ["violation-then-timeout", "permission-error"])


def _named(subject: str) -> str:
    return (
        f"NATS refused {subject} to this login; reading it needs a login that may publish {subject}, "
        f"such as the controller's, named by {CREDENTIALS_ENV}"
    )


class _Refusing:
    def __init__(self, js: Any, report: Callable[[Exception], Awaitable[None]], refused: set[str], mode: str) -> None:
        self._js = js
        self._report = report
        self._refused = refused
        self._mode = mode
        self.asked: list[str] = []

    def __getattr__(self, name: str) -> Any:
        return getattr(self._js, name)

    async def _refuse(self, subject: str) -> None:
        self.asked.append(subject)
        if subject not in self._refused:
            return
        error = nats_errors.Error(f'nats: permissions violation for publish to "{subject.lower()}"')
        if self._mode == "permission-error":
            raise error
        if self._mode == "violation-then-timeout":
            await self._report(error)
        raise nats_errors.TimeoutError

    async def account_info(self) -> Any:
        await self._refuse(ACCOUNT_INFO)
        return await self._js.account_info()

    async def stream_info(self, name: str, *args: Any) -> Any:
        await self._refuse(f"$JS.API.STREAM.INFO.{name}")
        return await self._js.stream_info(name, *args)


def _refusing(
    monkeypatch: pytest.MonkeyPatch, target: state_copy.NatsTarget, refused: set[str], mode: str
) -> _Refusing:
    report = getattr(getattr(target, "_client"), "_error_cb")
    fake = _Refusing(getattr(target, "_js"), report, refused, mode)
    monkeypatch.setattr(target, "_js", fake)
    return fake


@pytest.mark.feature("fleet-state-copy")
@MODES
def test_the_dry_count_marks_room_it_may_not_read_names_the_subject_and_exits_zero(
    redis: Any,
    target: state_copy.NatsTarget,
    url: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    mode: str,
) -> None:
    _seed(redis)
    fake = _refusing(monkeypatch, target, {ACCOUNT_INFO, ROUTING_INFO}, mode)

    assert state_copy.run(["routing", "hive-credentials"], "count", redis, target, {}) == 0

    routing, credentials = capsys.readouterr().out.splitlines()
    assert routing == (
        "routing: redis keys 1, bytes 12, mapped names 0, ttl ms 0; nats keys not readable; to write unknown; "
        "stream used not readable limit not readable, account used not readable limit not readable, "
        f"free unknown, fits unknown; not readable: {_named(ROUTING_INFO)}; not readable: {_named(ACCOUNT_INFO)}"
    )
    assert credentials.startswith("hive-credentials: redis keys 2, ")
    assert f"nats bucket absent, keys 0, only in nats 0; to write 2 keys, {len(PAGED) + 15} bytes; " in credentials
    assert credentials.endswith(
        f"stream used 0 limit {1 << 28}, account used not readable limit not readable, free unknown, fits unknown; "
        f"not readable: {_named(ACCOUNT_INFO)}"
    )
    assert fake.asked.count(ACCOUNT_INFO) == 1
    assert fake.asked.count(ROUTING_INFO) == 1
    assert target.violations.subjects == (
        [] if mode == "permission-error" else [ROUTING_INFO.lower(), ACCOUNT_INFO.lower()]
    )
    assert _streams(url) == {}


@pytest.mark.feature("fleet-state-copy")
def test_a_timeout_without_a_permissions_violation_is_raised_not_named_a_refusal(
    redis: Any, target: state_copy.NatsTarget, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed(redis)
    _refusing(monkeypatch, target, {ACCOUNT_INFO}, "plain-timeout")

    with pytest.raises(nats_errors.TimeoutError):
        state_copy.run(["routing"], "count", redis, target, {})


@pytest.mark.feature("fleet-state-copy")
@pytest.mark.parametrize(
    ("refused", "reason"),
    [
        ({ACCOUNT_INFO}, f"routing: its room cannot be read, so nothing is copied blind; {_named(ACCOUNT_INFO)}"),
        ({ROUTING_INFO}, f"routing: its NATS keys cannot be read, so nothing is copied blind; {_named(ROUTING_INFO)}"),
    ],
)
def test_apply_refuses_with_the_named_reason_when_it_may_not_read_the_room_and_writes_nothing(
    redis: Any,
    target: state_copy.NatsTarget,
    url: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    refused: set[str],
    reason: str,
) -> None:
    _seed(redis)
    _refusing(monkeypatch, target, refused, "violation-then-timeout")

    assert state_copy.run(["routing"], "apply", redis, target, {}) == 2

    captured = capsys.readouterr()
    assert captured.out == ""
    assert f"state-copy: refused {reason}" in captured.err
    assert _streams(url) == {}


ROUTING_CREATE = "$JS.API.STREAM.CREATE.KV_routing"


@pytest.mark.feature("fleet-state-copy")
def test_a_login_refused_the_store_ends_the_copy_at_the_first_ask_with_the_named_refusal(
    redis: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _seed(redis)
    username, password = secrets.token_urlsafe(18), secrets.token_urlsafe(24)
    refused = {"publish": {"allow": [">"], "deny": ["$JS.API.STREAM.CREATE.>"]}}
    authorization = {"users": [{"user": username, "password": password, "permissions": refused}]}
    opened: list[state_copy.NatsTarget] = []

    class Opened(state_copy.NatsTarget):
        def __init__(self, config: BusConfig) -> None:
            super().__init__(config)
            opened.append(self)

    monkeypatch.setattr(state_copy, "NatsTarget", Opened)
    monkeypatch.setattr(store, "redis_client", lambda: redis)
    monkeypatch.setenv("AGENTIHOOKS_BUS", "nats")
    monkeypatch.delenv(CREDENTIALS_ENV, raising=False)
    monkeypatch.delenv(SWITCH, raising=False)
    with nats_server.running(tmp_path / "refusing", authorization=authorization) as found:
        login = found.replace("://", f"://{username}:{password}@")
        monkeypatch.setenv("AGENTIHOOKS_BUS_URL", login)

        assert state_copy.main(["routing", "--apply"]) == 2

        assert _streams(login) == {}
    assert [one.violations.subjects for one in opened] == [[ROUTING_CREATE.lower()]]
    captured = capsys.readouterr()
    assert captured.out == ""
    assert (
        f"state-copy: refused routing: its store cannot be opened, so nothing is copied; {_named(ROUTING_CREATE)}\n"
        in captured.err
    )


@pytest.mark.feature("fleet-state-copy")
def test_a_store_without_a_leader_is_asked_again_and_the_copy_lands(
    redis: Any, target: state_copy.NatsTarget, url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    _seed(redis)
    client = getattr(target, "_client")
    ask = client.request
    asked: list[str] = []

    async def request(subject: str, *args: Any, **kwargs: Any) -> Any:
        if subject == ROUTING_CREATE:
            asked.append(subject)
            if len(asked) < 3:
                raise nats_errors.TimeoutError
        return await ask(subject, *args, **kwargs)

    monkeypatch.setattr(client, "request", request)

    assert state_copy.run(["routing"], "apply", redis, target, {}) == 0
    assert len(asked) == 3
    assert _bus_value(url, "routing", "settings") == b'{"dummy": 1}'


@pytest.mark.feature("fleet-state-copy")
@MODES
def test_verify_names_the_subject_it_may_not_read_instead_of_failing_with_a_traceback(
    redis: Any,
    target: state_copy.NatsTarget,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    mode: str,
) -> None:
    _seed(redis)
    assert state_copy.run(["routing"], "apply", redis, target, {}) == 0
    capsys.readouterr()
    _refusing(monkeypatch, target, {ACCOUNT_INFO}, mode)

    assert state_copy.run(["routing"], "verify", redis, target, {}) == 0
    assert (
        capsys.readouterr().out == "routing: same; redis keys 1, nats keys 1, missing 0, only in nats 0, differing 0\n"
    )

    _refusing(monkeypatch, target, {ACCOUNT_INFO, ROUTING_INFO}, mode)

    assert state_copy.run(["routing"], "verify", redis, target, {}) == 1
    assert capsys.readouterr().out == (
        f"routing: unknown; redis keys 1, nats keys not readable; not readable: {_named(ROUTING_INFO)}\n"
    )


SWITCH = state.BUS_BUCKETS_ENV
FIVE = "metrics-interval,fleet-checkpoint,routing,names,operator-words"
CONTROLLER = "agentihooks-swarm-controller"


class Deployments:
    def __init__(self, status: int, containers: list[dict[str, Any]]) -> None:
        self.status, self.containers = status, containers
        self.paths: list[tuple[str, str]] = []

    def send(self, method: str, path: str) -> tuple[int, Any]:
        self.paths.append((method, path))
        return self.status, {"spec": {"template": {"spec": {"containers": self.containers}}}}


@pytest.mark.feature("fleet-state-cutover")
def test_a_cutover_copies_every_store_off_the_live_switch_and_verifies_each_one_it_switches_on(
    redis: Any, target: state_copy.NatsTarget, url: str, capsys: pytest.CaptureFixture[str]
) -> None:
    _seed(redis)

    assert state_copy.cutover(list(state.FLEET_BUCKETS), redis, target, {SWITCH: FIVE}, "") == 0

    lines = capsys.readouterr().out.splitlines()
    assert [line.split(":")[0] for line in lines] == [
        *(bucket for bucket in FIVE.split(",") for _ in range(2)),
        "hives",
        "hive-credentials",
    ]
    assert "operator-words: same; redis keys 1, nats keys 1, missing 0, only in nats 0, differing 0" in lines
    assert "hive-credentials: left alone, logins are never copied" in lines
    assert sorted(_streams(url)) == sorted(f"KV_{bucket}" for bucket in COPIED)


@pytest.mark.feature("fleet-state-cutover")
def test_a_cutover_whose_switch_is_already_live_writes_nothing_even_when_redis_moved_on(
    redis: Any, target: state_copy.NatsTarget, url: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert state_copy.cutover(list(state.FLEET_BUCKETS), redis, target, {}, "") == 0
    assert capsys.readouterr().out == "state-copy: nothing to cut over; the live switch lists no store\n"
    assert _streams(url) == {}
    _seed(redis)
    state_copy.cutover(list(state.FLEET_BUCKETS), redis, target, {SWITCH: FIVE}, "")
    written = _streams(url)
    capsys.readouterr()
    RedisStateStore(redis, "routing").update("settings", b'{"dummy": 2}', 1)

    assert state_copy.cutover(list(state.FLEET_BUCKETS), redis, target, {SWITCH: FIVE}, FIVE) == 0

    assert capsys.readouterr().out == f"state-copy: nothing to cut over; the live switch lists {FIVE}\n"
    assert _streams(url) == written
    assert _bus_value(url, "routing", "settings") == b'{"dummy": 1}'


@pytest.mark.feature("fleet-state-cutover")
def test_a_cutover_keeps_a_store_already_live_on_the_bus_and_copies_only_the_rest(
    redis: Any, target: state_copy.NatsTarget, url: str, capsys: pytest.CaptureFixture[str]
) -> None:
    _seed(redis)

    assert state_copy.cutover(["routing", "names"], redis, target, {SWITCH: "routing,names"}, "routing") == 0

    assert capsys.readouterr().out.splitlines() == [
        "routing: kept, its switch is already on",
        "names: wrote 1 of 1 keys, 0 unchanged, 0 only in nats kept",
        "names: same; redis keys 1, nats keys 1, missing 0, only in nats 0, differing 0",
    ]
    assert sorted(_streams(url)) == ["KV_names"]


@pytest.mark.feature("fleet-state-cutover")
def test_a_cutover_fails_on_a_verify_gap_and_refuses_a_pinned_live_list(
    redis: Any,
    target: state_copy.NatsTarget,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _seed(redis)
    monkeypatch.setattr(state_copy, "apply", lambda bucket, source, target: f"{bucket}: skipped")

    assert state_copy.cutover(["routing"], redis, target, {SWITCH: "routing"}, "") == 1
    assert "routing: differs; redis keys 1, nats keys 0, missing 1, only in nats 0, differing 0" in (
        capsys.readouterr().out
    )

    assert state_copy.cutover(["routing"], redis, target, {SWITCH: "routing"}, "fencing") == 2
    assert f"state-copy: refused {SWITCH} cannot list fencing; those buckets stay on Redis" in capsys.readouterr().err


@pytest.mark.feature("fleet-state-cutover")
@pytest.mark.parametrize(
    ("containers", "found"),
    [
        (
            [
                {"name": "jump"},
                {"name": "controller", "env": [{"name": "X", "value": "y"}, {"name": SWITCH, "value": FIVE}]},
            ],
            FIVE,
        ),
        ([{"name": "controller", "env": [{"name": "X", "value": "y"}]}], ""),
        ([{"name": "controller"}], ""),
    ],
)
def test_the_live_switch_is_the_named_containers_value_in_its_deployment(
    containers: list[dict[str, Any]], found: str
) -> None:
    api = Deployments(200, containers)

    assert state_copy.live_switch(api, "swarm", f"{CONTROLLER}/controller") == found
    assert api.paths == [("GET", f"/apis/apps/v1/namespaces/swarm/deployments/{CONTROLLER}")]


@pytest.mark.feature("fleet-state-cutover")
@pytest.mark.parametrize(
    ("status", "containers", "workload", "reason"),
    [
        (404, [], f"{CONTROLLER}/controller", f"the API server answered 404 for swarm/{CONTROLLER}"),
        (200, [{"name": "jump"}], f"{CONTROLLER}/controller", f"swarm/{CONTROLLER} runs no container controller"),
        (
            200,
            [{"name": "controller", "env": [{"name": SWITCH, "valueFrom": {"configMapKeyRef": {}}}]}],
            f"{CONTROLLER}/controller",
            f"swarm/{CONTROLLER} takes {SWITCH} from a reference",
        ),
        (200, [], CONTROLLER, f"--cutover takes DEPLOYMENT/CONTAINER, not '{CONTROLLER}'"),
    ],
)
def test_a_live_switch_it_cannot_read_is_refused_with_its_reason(
    status: int, containers: list[dict[str, Any]], workload: str, reason: str
) -> None:
    with pytest.raises(state_copy.Refused, match=f"^{re.escape(reason)}$"):
        state_copy.live_switch(Deployments(status, containers), "swarm", workload)


@pytest.mark.feature("fleet-state-cutover")
def test_the_cutover_command_reads_the_live_switch_in_cluster_and_refuses_when_it_cannot(
    redis: Any, url: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.swarm_v2.kubernetes import client

    _seed(redis)
    api = Deployments(200, [{"name": "controller", "env": [{"name": SWITCH, "value": ""}]}])
    monkeypatch.setattr(store, "redis_client", lambda: redis)
    monkeypatch.setattr(client, "ACCOUNT", tmp_path)
    monkeypatch.setattr(client.KubeHttp, "in_cluster", staticmethod(lambda environ: api))
    monkeypatch.setenv("AGENTIHOOKS_BUS", "nats")
    monkeypatch.setenv("AGENTIHOOKS_BUS_URL", url)
    monkeypatch.setenv(SWITCH, "routing")
    monkeypatch.delenv(CREDENTIALS_ENV, raising=False)

    assert state_copy.main(["routing", "--cutover", f"{CONTROLLER}/controller"]) == 2
    assert "state-copy: refused the cutover, its live switch is unread: " in capsys.readouterr().err
    assert api.paths == []
    assert _streams(url) == {}

    (tmp_path / "namespace").write_text("swarm\n")

    assert state_copy.main(["routing", "--cutover", f"{CONTROLLER}/controller"]) == 0
    assert api.paths == [("GET", f"/apis/apps/v1/namespaces/swarm/deployments/{CONTROLLER}")]
    assert capsys.readouterr().out.splitlines() == [
        "routing: wrote 1 of 1 keys, 0 unchanged, 0 only in nats kept",
        "routing: same; redis keys 1, nats keys 1, missing 0, only in nats 0, differing 0",
    ]
    assert _bus_value(url, "routing", "settings") == b'{"dummy": 1}'


def _legacy_swarm(redis: Any) -> dict[str, dict[str, str]]:
    registry = naming.NameRegistry(redis)
    redis.hset(registry.key("codes"), "c0ffee", '{"swarm": "old", "ledger": "old", "repo": "/old"}')
    redis.hset(registry.key("code-of"), "old", "c0ffee")
    redis.hset(registry.key("seq", "c0ffee"), mapping={"engineer": "2"})
    redis.hset(registry.key("seq", "beef00"), mapping={"ci": "7"})
    rows: dict[str, dict[str, str]] = {}
    for number in (1, 2):
        name = naming.build("engineer", "c0ffee", number)
        redis.rpush(registry.key("names", "c0ffee"), name)
        rows[name] = dict(zip(naming.SPAWN_FIELDS, ("engineer", str(number), "c0ffee", "old", "s", str(number), "0")))
        redis.hset(registry.key("name", name), mapping=rows[name])
    redis.set(registry.key("alias", "engineer-old"), naming.build("engineer", "c0ffee", 1))
    redis.sadd(registry.key("aliases-of", naming.build("engineer", "c0ffee", 1)), "engineer-old")
    return rows


@pytest.mark.feature("fleet-state-copy")
def test_a_swarm_whose_names_live_only_in_the_legacy_keys_keeps_every_row_alias_and_counter_on_the_bus(
    redis: Any, target: state_copy.NatsTarget, url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    rows = _legacy_swarm(redis)
    RedisStateStore(redis, "names").create(name_state.state_key("seq", "c0ffee"), b'{"engineer": 3}')

    assert state_copy.run(["names"], "apply", redis, target, {}) == 0
    assert state_copy.run(["names"], "verify", redis, target, {}) == 0

    monkeypatch.setenv(state.BUS_BUCKETS_ENV, "names")
    bus = nats.open_bus(BusConfig(backend="nats", url=url, provision=False))
    try:
        registry = naming.NameRegistry(redis)
        registry.__dict__["names_state"] = name_state.NameState(redis, bus.state("names", fleet=True))
        assert registry.names_state.legacy is None
        assert registry.code_of("old") == "c0ffee"
        assert registry.swarm("c0ffee") == {"swarm": "old", "ledger": "old", "repo": "/old"}
        assert registry._seq("c0ffee") == {"engineer": 3}  # pyright: ignore[reportPrivateUsage]
        assert registry._seq("beef00") == {"ci": 7}  # pyright: ignore[reportPrivateUsage]
        assert registry.names("old") == [{"name": name, **(name_state.row(raw) or {})} for name, raw in rows.items()]
        assert registry.resolve("engineer-old") == naming.build("engineer", "c0ffee", 1)
        assert registry.aliases(naming.build("engineer", "c0ffee", 1)) == ["engineer-old"]
        assert registry.next("old", "eng") == naming.build("engineer", "c0ffee", 4)
    finally:
        bus.close()
