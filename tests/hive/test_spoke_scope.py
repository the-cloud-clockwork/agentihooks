import asyncio
import threading
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, Mock

import pytest
from nats.js.errors import NotFoundError

from scripts.doctor.priming import doctor_slug
from scripts.events import nats, nkey
from scripts.events.config import BusConfig
from scripts.hive import execution_stop, lanes, nats_grant, presence

pytestmark = pytest.mark.unit

SWARM = "rig-grade-swarm"


def _creds(swarms: tuple[str, ...] | None) -> str:
    account, user = nkey.create(nkey.ACCOUNT), nkey.create(nkey.USER)
    claims = nats_grant.member_claims(user.public, swarms, member="hive-one")
    return nkey.creds(nkey.encode_jwt(account, user.public, "hive-one", claims), user.seed)


def _store(slugs: list[str]) -> SimpleNamespace:
    return SimpleNamespace(slugs=lambda: slugs, config=lambda slug: SimpleNamespace(slug=slug, engine="events"))


@pytest.mark.parametrize(
    ("swarms", "expected"),
    [
        ((SWARM,), frozenset({SWARM})),
        (("a", "b"), frozenset({"a", "b"})),
        ((), frozenset()),
        (None, None),
    ],
)
@pytest.mark.feature("hive-spoke-scope")
def test_a_member_grant_reads_back_the_swarms_it_is_scoped_to(
    swarms: tuple[str, ...] | None, expected: frozenset[str] | None
) -> None:
    claims = nats_grant.member_claims("member", swarms, member="hive-one")
    assert nats_grant.granted_swarms(claims) == expected


@pytest.mark.parametrize(
    ("claims", "expected"),
    [
        ({}, None),
        ({"pub": {"deny": [">"]}}, None),
        ({"sub": {"deny": [">"]}}, frozenset()),
    ],
)
@pytest.mark.feature("hive-spoke-scope")
def test_a_grant_missing_its_subscribe_section_or_allow_list_reads_back_safely(
    claims: dict[str, dict[str, list[str]]], expected: frozenset[str] | None
) -> None:
    assert nats_grant.granted_swarms(claims) == expected


@pytest.mark.feature("hive-spoke-scope")
def test_the_lane_loop_serves_only_the_swarms_its_bus_credential_is_scoped_to(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    creds = _creds((SWARM,))
    bus = Mock()
    served: list[list[str]] = []
    monkeypatch.setattr(BusConfig, "from_environ", classmethod(lambda cls, environ: BusConfig(credentials=creds)))
    monkeypatch.setattr("scripts.events.factory.open_bus", lambda config: bus)
    monkeypatch.setattr("scripts.swarm.store.connect", lambda: _store([SWARM, doctor_slug(SWARM)]))
    monkeypatch.setattr("scripts.swarm.runtime.worker_runtime", lambda: None)
    monkeypatch.setattr("scripts.swarm_v2.runtime.local.LocalHerdrRuntime", lambda runtime: runtime)
    monkeypatch.setattr("scripts.swarm.commands.hive_id", lambda: "hive-one")
    monkeypatch.setattr(lanes, "run", lambda store, *rest: served.append(store.slugs()))

    lanes._loop({})

    assert served == [[SWARM]]
    bus.close.assert_called_once_with()


@pytest.mark.feature("hive-spoke-scope")
def test_a_swarm_outside_the_hive_scope_gets_no_spoke_no_stopper_and_no_beat(monkeypatch: pytest.MonkeyPatch) -> None:
    store = lanes.scoped(_store([SWARM, doctor_slug(SWARM), "foreign"]), _creds((SWARM,)))
    bus = Mock()
    bus.for_swarm.side_effect = lambda slug: slug
    monkeypatch.setattr(lanes, "fit", lambda store, hive: None)

    built = lanes.spokes(store, bus, Mock(), "hive-one", ("eng", "ci", "plan"), {})
    assert [(spoke.config.swarm.slug, spoke.config.lane) for spoke in built] == [
        (SWARM, "eng"),
        (SWARM, "ci"),
        (SWARM, "plan"),
    ]

    class Answering:
        def __init__(self, bus: Any, swarm: str, hive: str, runtime: Any) -> None:
            self.swarm = swarm

        def poll(self) -> list[str]:
            return [self.swarm]

    monkeypatch.setattr(execution_stop, "Stopper", Answering)
    held: dict[str, Any] = {}
    assert lanes.stop_once(store, bus, Mock(), "hive-one", held) == [SWARM]
    assert list(held) == [SWARM]

    beaten: list[str] = []
    monkeypatch.setattr(presence, "beat", lambda scoped_bus, hive, now: beaten.append(scoped_bus))
    lanes.beat(store, bus, "hive-one")
    assert beaten == [SWARM]


@pytest.mark.feature("hive-spoke-scope")
def test_a_hive_without_a_credential_or_with_an_unscoped_one_serves_every_swarm() -> None:
    store = _store([SWARM, doctor_slug(SWARM)])
    assert lanes.scoped(store, None) is store
    assert lanes.scoped(store, _creds(None)) is store
    assert lanes.scoped(store, _creds(())).slugs() == []


@pytest.mark.feature("hive-spoke-scope")
def test_the_scoped_store_passes_every_other_read_to_the_store() -> None:
    store = _store([SWARM])
    store.redis = object()
    scoped = lanes.scoped(store, _creds((SWARM,)))
    assert scoped.redis is store.redis
    assert scoped.config(SWARM).slug == SWARM


@pytest.mark.parametrize("legacy", [False, True])
@pytest.mark.feature("hive-spoke-scope")
def test_every_stream_opened_by_the_spokes_has_a_stream_info_grant(
    monkeypatch: pytest.MonkeyPatch, legacy: bool
) -> None:
    monkeypatch.setattr(lanes, "fit", lambda store, hive: None)
    requested: list[str] = []

    async def stream_info(name: str) -> SimpleNamespace:
        requested.append(f"$JS.API.STREAM.INFO.{name}")
        if not legacy and name.startswith("AGENTIHOOKS_"):
            raise NotFoundError
        return SimpleNamespace()

    root: Any = object.__new__(nats.NatsBus)
    root._config = BusConfig(scoped=True, provision=False)
    root._loop = SimpleNamespace(run=asyncio.run, closed=False)
    root._js = SimpleNamespace(stream_info=AsyncMock(side_effect=stream_info))
    root._lock = threading.Lock()
    root._views = {}
    root._readers = None
    root.lab_heads = object()
    store = lanes.scoped(_store([SWARM, doctor_slug(SWARM)]), _creds((SWARM,)))
    built = lanes.spokes(store, root, SimpleNamespace(), "hive-one", ("eng", "ci", "plan"), {})
    assert {spoke.config.swarm.slug for spoke in built} == {SWARM}
    assert requested
    allowed = nats_grant.member_claims("member", (SWARM,), member="hive-one")["pub"]["allow"]
    assert set(requested) <= set(allowed)
