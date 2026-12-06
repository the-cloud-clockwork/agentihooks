import asyncio
import threading
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock

import pytest
from nats.js.errors import NotFoundError

from scripts.doctor.priming import doctor_slug
from scripts.events import nats, subjects
from scripts.events.config import BusConfig
from scripts.events.resource_names import legacy_stream_name
from scripts.hive import lanes, nats_grant

pytestmark = pytest.mark.unit


@pytest.mark.parametrize("swarm", ["rig-grade-swarm", "s" * 64])
@pytest.mark.feature("hive-doctor-stream-info")
def test_a_scoped_hive_can_read_only_its_doctor_stream_metadata(swarm: str) -> None:
    claims = nats_grant.member_claims("member", (swarm,), member="hive-one")
    allowed = claims["pub"]["allow"]
    doctor = doctor_slug(swarm)
    streams = {
        name
        for resource in ("EVENTS", "DEAD")
        for name in (subjects.stream_name(doctor, resource), legacy_stream_name(doctor, resource))
    }
    assert {subject for subject in allowed if any(name in subject for name in streams)} == {
        f"$JS.API.STREAM.INFO.{name}" for name in streams
    }
    other = doctor_slug("foreign")
    assert all(
        f"$JS.API.STREAM.INFO.{name}" not in allowed
        for resource in ("EVENTS", "DEAD")
        for name in (subjects.stream_name(other, resource), legacy_stream_name(other, resource))
    )
    assert claims["pub"]["deny"] == list(nats_grant.MEMBER_DENY)
    assert f"{subjects.PREFIX}.{doctor}.>" not in allowed


@pytest.mark.parametrize("include_doctor", [False, True])
@pytest.mark.parametrize("legacy", [False, True])
@pytest.mark.feature("hive-doctor-stream-info")
def test_every_stream_opened_by_the_spokes_has_a_stream_info_grant(
    monkeypatch: pytest.MonkeyPatch, include_doctor: bool, legacy: bool
) -> None:
    swarm = "rig-grade-swarm"
    slugs = [swarm, doctor_slug(swarm)] if include_doctor else [swarm]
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
    root.lab_heads = object()
    store = SimpleNamespace(
        slugs=lambda: slugs,
        config=lambda slug: SimpleNamespace(slug=slug, engine="events"),
    )
    monkeypatch.setattr(lanes, "fit", lambda store, hive: None)
    built = lanes.spokes(store, root, SimpleNamespace(), "hive-one", ("eng", "ci", "plan"), {})
    assert {spoke.config.swarm.slug for spoke in built} == set(slugs)
    assert requested
    allowed = nats_grant.member_claims("member", (swarm,), member="hive-one")["pub"]["allow"]
    assert set(requested) <= set(allowed)


@pytest.mark.feature("hive-doctor-stream-info")
def test_an_unscoped_or_unassigned_hive_gets_no_doctor_specific_grants() -> None:
    doctor = doctor_slug("rig-grade-swarm")
    stream = subjects.stream_name(doctor, "EVENTS")
    for swarms in (None, ()):
        allowed = nats_grant.member_claims("member", swarms, member="hive-one")["pub"].get("allow", [])
        assert f"$JS.API.STREAM.INFO.{stream}" not in allowed
