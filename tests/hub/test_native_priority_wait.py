import json
from collections.abc import Callable, Iterator, Mapping
from typing import Any
from unittest.mock import Mock

import pytest

from scripts import launch_admission as native
from scripts import seat_priority as p
from scripts.events import factory
from scripts.events.config import BusConfig
from scripts.hive import account_slots, admission
from scripts.swarm import capacity, local_slots
from tests.hive.test_expert_account_room import _accounts
from tests.hive.test_hive_cap import hives as hives
from tests.swarm.test_events_placement import rig as rig
from tests.swarm.test_readiness import SLUG


@pytest.fixture
def caller(hives: Callable[..., Any], monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    found = hives(hive_a=2)
    found.reading.update(total_mb=1000000, available_mb=1000000, sessions={"claude": ["first", "second"]})
    found.environ = {
        native.SWARM: SLUG,
        native.SESSION: "not-live",
        native.LANE: "eng",
        "AGENTIHOOKS_PROFILE": "expert",
        account_slots.OWNER_ENV: f"{SLUG}/native-task",
    }
    found.identity = p.Request(f"{SLUG}/native-expert", "eng", "expert", "hive-a", f"{SLUG}/native-task")
    found.wire = Mock(wraps=found.bus)
    found.wire.close = Mock()

    def config(_environ: Mapping[str, str]) -> BusConfig:
        return BusConfig(scoped=True)

    def opened(_config: BusConfig) -> Any:
        return found.wire

    monkeypatch.setattr(BusConfig, "from_environ", config)
    monkeypatch.setattr(factory, "open_bus", opened)
    monkeypatch.setattr(native, "connect", lambda _environ: found.rig.store)
    monkeypatch.setattr(native, "sessions", lambda: [])
    monkeypatch.setattr(native, "hive_id", lambda: "hive-a")
    monkeypatch.setattr(local_slots, "live", set)
    monkeypatch.setattr(native.headroom, "measure", lambda *_args, **_kwargs: found.reading)
    yield found
    native.finish(False)


@pytest.mark.feature("seat-priority-slot-order")
@pytest.mark.parametrize("refusal", ["physical", "memory"])
def test_native_preflight_remembers_a_hub_qualified_expert_before_host_refusals(caller: Any, refusal: str) -> None:
    if refusal == "memory":
        caller.reading["available_mb"] = 0
    with pytest.raises(RuntimeError, match="hive") as raised:
        native.check(caller.environ, "native-expert", "claude")
    for resource in ("hive:hive-a", "slots:hive-a"):
        saved = caller.rig.redis.hgetall(p.key(resource))
        assert set(saved) == {caller.identity.identity}
        assert json.loads(saved[caller.identity.identity])["reason"] == str(raised.value)
    assert admission.pending(caller.rig.redis, "hive-a") == 0


@pytest.mark.feature("seat-priority-slot-order")
@pytest.mark.parametrize("closed", ["quota", "occupied"])
def test_an_account_ineligible_native_expert_never_remembers_a_physical_wait(
    caller: Any, monkeypatch: pytest.MonkeyPatch, closed: str
) -> None:
    _accounts(
        monkeypatch,
        capacity.Account(
            "claude", "claude-free", "OPEN", 0 if closed == "quota" else 8, None, 0 if closed == "quota" else 90, 8
        ),
    )
    with pytest.raises(RuntimeError, match="hive"):
        native.check(caller.environ, "native-expert", "claude")
    for resource in ("hive:hive-a", "slots:hive-a"):
        assert caller.rig.redis.hgetall(p.key(resource)) == {}


@pytest.mark.feature("seat-priority-slot-order")
def test_a_native_retry_rechecks_account_eligibility_before_retaining_its_wait(
    caller: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    rows = _accounts(monkeypatch, capacity.Account("claude", "claude-free", "OPEN", 0, None, 90, 8))
    with pytest.raises(RuntimeError, match="hive"):
        native.check(caller.environ, "native-expert", "claude")
    assert caller.rig.redis.hgetall(p.key("hive:hive-a"))
    rows[:] = [capacity.Account("claude", "claude-free", "OPEN", 0, None, 0, 8)]
    with pytest.raises(RuntimeError, match="hive"):
        native.check(caller.environ, "native-expert", "claude")
    for resource in ("hive:hive-a", "slots:hive-a"):
        assert caller.rig.redis.hgetall(p.key(resource)) == {}


@pytest.mark.feature("seat-priority-slot-order")
def test_a_qualified_native_intent_stays_until_its_launch_is_seated(caller: Any) -> None:
    caller.reading["sessions"] = {"claude": []}
    assert native.check(caller.environ, "native-expert", "claude")
    for resource in ("hive:hive-a", "slots:hive-a"):
        assert set(caller.rig.redis.hgetall(p.key(resource))) == {caller.identity.identity}
    native.finish(True)
    for resource in ("hive:hive-a", "slots:hive-a"):
        assert caller.rig.redis.hgetall(p.key(resource)) == {}
    assert admission.pending(caller.rig.redis, "hive-a") == 1


@pytest.mark.feature("seat-priority-slot-order")
@pytest.mark.parametrize("unanswered", [False, True])
def test_an_unavailable_native_qualification_keeps_no_old_hive_wait_or_extra_place(
    caller: Any, unanswered: bool
) -> None:
    caller.reading["sessions"] = {"claude": []}
    for resource in ("hive:hive-a", "slots:hive-a"):
        p.remember(caller.rig.redis, resource, caller.identity, "earlier qualified wait")
    if unanswered:
        caller.wire.request.side_effect = TimeoutError("hub did not answer")
    else:
        caller.wire.request.return_value = json.dumps(
            {"ok": False, "error": "unknown slot operation 'priority_wait'"}
        ).encode()
    assert native.check(caller.environ, "native-expert", "claude")
    for resource in ("hive:hive-a", "slots:hive-a"):
        assert caller.rig.redis.hgetall(p.key(resource)) == {}
    assert admission.pending(caller.rig.redis, "hive-a") == 1


@pytest.mark.feature("seat-priority-slot-order")
def test_a_late_native_qualification_answer_cannot_create_a_server_side_wait(caller: Any) -> None:
    caller.reading["sessions"] = {"claude": []}
    caller.late = []

    def delayed(subject: str, data: bytes, timeout_ms: int) -> bytes:
        caller.late.append((subject, data, timeout_ms))
        raise TimeoutError("qualification answer lost")

    caller.wire.request.side_effect = delayed
    assert native.check(caller.environ, "native-expert", "claude")
    assert len(caller.late) == 1
    for request in caller.late:
        caller.bus.request(*request)
    for resource in ("hive:hive-a", "slots:hive-a"):
        assert caller.rig.redis.hgetall(p.key(resource)) == {}


@pytest.mark.feature("seat-priority-slot-order")
def test_native_qualification_dry_run_never_remembers_or_reserves_a_place(caller: Any) -> None:
    with pytest.raises(RuntimeError, match="hive"):
        native.check(caller.environ, "native-expert", "claude", dry_run=True)
    for resource in ("hive:hive-a", "slots:hive-a"):
        assert caller.rig.redis.hgetall(p.key(resource)) == {}
    assert admission.pending(caller.rig.redis, "hive-a") == 0


@pytest.mark.feature("seat-priority-slot-order")
def test_a_native_reservation_race_never_replaces_the_account_qualified_actor_wait(
    caller: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    caller.reading["sessions"] = {"claude": []}
    rows = _accounts(monkeypatch, capacity.Account("claude", "claude-free", "OPEN", 0, None, 90, 8))
    original = admission.reserve_successor

    def raced(
        redis: Any, machine: str, member: str | p.Request, limit: int, predecessor: str = "", **kwargs: Any
    ) -> admission.Reservation | None:
        p.remember(redis, f"hive:{machine}", p.Request("other/master", "master"), "late higher request")
        p.remember(redis, f"hive:{machine}", p.Request("other/master-two", "master"), "second late higher request")
        return original(redis, machine, member, limit, predecessor, **kwargs)

    monkeypatch.setattr(admission, "reserve_successor", raced)
    with pytest.raises(RuntimeError, match="hive"):
        native.check(caller.environ, "native-expert", "claude")
    actor = next(
        wait for wait in p.waiting(caller.rig.redis, "hive:hive-a") if wait.request.identity == caller.identity.identity
    )
    assert actor.request == caller.identity
    monkeypatch.setattr(admission, "reserve_successor", original)
    p.forget(caller.rig.redis, "hive:hive-a", "other/master")
    p.forget(caller.rig.redis, "hive:hive-a", "other/master-two")
    rows[:] = [capacity.Account("claude", "claude-free", "OPEN", 0, None, 0, 8)]
    assert native.check(caller.environ, "native-expert", "claude")
    assert caller.rig.redis.hgetall(p.key("hive:hive-a")) == {}
