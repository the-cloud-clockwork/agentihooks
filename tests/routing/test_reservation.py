import json
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from scripts.routing import reservation
from scripts.routing.master_account import MasterAccount
from scripts.storage.errors import StoreGone


@pytest.fixture(autouse=True)
def unavailable_live_masters(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.swarm import store

    monkeypatch.setattr(store, "connect", Mock(side_effect=OSError("live seats unavailable")))


@pytest.mark.feature("worker-master-slot-gate")
@pytest.mark.parametrize(("week_left", "closed"), [(71.0, False), (70.0, True), (0.0, True), (None, False)])
def test_slot_gate_matches_only_its_harness_subscription_and_normalized_account(
    week_left: float | None, closed: bool
) -> None:
    gate = reservation.SlotGate("claude", frozenset({"a-b"}))
    assert gate.closes("a-b", week_left) is closed
    assert gate.closes_row("claude", "subscription", "a_b", week_left) is closed
    assert not gate.closes_row("codex", "subscription", "a-b", week_left)
    assert not gate.closes_row("claude", "api", "a-b", week_left)
    assert not gate.closes("other", week_left)
    assert gate.reason == reservation.WORKER_REASON


@pytest.mark.feature("worker-master-slot-gate")
def test_slot_gate_keeps_all_login_slots_when_live_seats_are_unreadable(monkeypatch: pytest.MonkeyPatch) -> None:
    accounts = (
        MasterAccount("claude", "first"),
        MasterAccount("claude", "next_slot", slot=2),
        MasterAccount("codex", "cx"),
    )
    load = Mock(return_value=accounts)
    monkeypatch.setattr(reservation.master_account, "load_logins", load)
    monkeypatch.setattr(reservation, "interactive_sessions", Mock(side_effect=AssertionError("master census")))
    environ = {"AGENTIHOOKS_RUNTIME_BACKEND": "kubernetes"}
    assert reservation.slot_gate("claude", environ) == reservation.SlotGate("claude", frozenset({"first", "next-slot"}))
    assert reservation.slot_gate("codex", environ).accounts == frozenset({"cx"})
    load.assert_called_with(environ)


@pytest.mark.feature("worker-master-slot-gate")
@pytest.mark.parametrize("error", [OSError, StoreGone])
def test_slot_gate_handles_an_unreadable_login_list(monkeypatch: pytest.MonkeyPatch, error: type[Exception]) -> None:
    monkeypatch.setattr(reservation.master_account, "load_logins", Mock(side_effect=error("unreachable")))
    assert reservation.slot_gate("claude", {}) == reservation.SlotGate("claude", frozenset())


def _process(proc: Path, pid: int, argv: list[str], env: dict[str, str], comm: str) -> None:
    root = proc / str(pid)
    root.mkdir(parents=True)
    (root / "cmdline").write_bytes(b"\0".join(part.encode() for part in argv) + b"\0")
    (root / "environ").write_bytes(b"\0".join(f"{k}={v}".encode() for k, v in env.items()) + b"\0")
    (root / "comm").write_text(comm + "\n")
    (root / "stat").write_text(f"{pid} ({comm}) S 1 1 1 0 -1\n")


def test_interactive_sessions_count_the_slug_marker(tmp_path: Path) -> None:
    _process(tmp_path, 10, ["claude"], {"AH_ROUTE_INTERACTIVE_main": "1"}, "claude")
    _process(tmp_path, 11, ["claude"], {"AH_ROUTE_INTERACTIVE_main": "1"}, "claude")
    _process(tmp_path, 12, ["claude"], {"AH_CC_TOKEN_main": "x"}, "claude")
    _process(tmp_path, 13, ["claude"], {"AH_ROUTE_INTERACTIVE_other": "1"}, "claude")
    _process(tmp_path, 14, ["claude", "-p"], {"AH_ROUTE_INTERACTIVE_main": "1"}, "claude")
    _process(tmp_path, 15, ["codex"], {"AH_ROUTE_INTERACTIVE_default": "1"}, "codex")
    assert reservation.interactive_sessions("claude", "main", tmp_path) == 2
    assert reservation.interactive_sessions("codex", "default", tmp_path) == 1
    assert reservation.interactive_sessions("claude", "default", tmp_path) == 0
    assert reservation.interactive_sessions("claude", "main", tmp_path / "missing") == 0
    (tmp_path / "self").mkdir()
    assert reservation.interactive_sessions("claude", "main", tmp_path) == 2


@pytest.mark.feature("worker-master-slot-gate")
def test_slot_gate_reads_the_declared_login_for_each_harness(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(reservation.master_account, "load_logins", lambda env: (MasterAccount("claude", "slot"),))
    gate = reservation.slot_gate("claude", {})
    assert gate.accounts == frozenset({"slot"})
    assert gate.closes("slot", 30.0)
    assert reservation.slot_gate("codex", {}).accounts == frozenset()


@pytest.mark.feature("worker-master-slot-gate")
def test_slot_gate_asks_for_the_live_masters_of_its_environment_and_tells_whether_they_answered(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    environ = {"AGENTIHOOKS_RUNTIME_BACKEND": "kubernetes"}
    live = Mock(return_value=(MasterAccount("claude", "live"),))
    monkeypatch.setattr(reservation.master_account, "load_live", live)
    monkeypatch.setattr(reservation.master_account, "load_logins", lambda env: (MasterAccount("claude", "slot"),))
    gate = reservation.slot_gate("claude", environ)
    assert (gate.accounts, gate.answered) == (frozenset({"live"}), True)
    live.assert_called_once_with(environ)
    live.side_effect = OSError("live seats unavailable")
    gate = reservation.slot_gate("claude", environ)
    assert (gate.accounts, gate.answered) == (frozenset({"slot"}), False)
    monkeypatch.setattr(reservation.master_account, "load_logins", Mock(side_effect=OSError("unreachable")))
    gate = reservation.slot_gate("claude", environ)
    assert (gate.accounts, gate.answered) == (frozenset(), False)


@pytest.mark.parametrize(
    ("environ", "expected"),
    [
        ({"AH_ROUTE_INTERACTIVE_main": "1"}, True),
        ({"AGENTIHOOKS_AGENT_NAME": "master@1"}, True),
        ({"AGENTIHOOKS_AGENT_NAME": "engineer@1"}, False),
        ({"AGENTIHOOKS_AGENT_NAME": "master-x"}, False),
        ({"AGENTIHOOKS_AGENT_NAME": "masterful@1"}, False),
        ({"X_AH_ROUTE_INTERACTIVE_main": "1"}, False),
        ({"AH_CC_TOKEN_main": "x"}, False),
        ({}, False),
    ],
)
def test_is_master_session(environ: dict[str, str], expected: bool) -> None:
    assert reservation.is_master_session(environ) is expected


def test_launch_slot_reading_keeps_the_exact_decision_arguments(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.hive import registry
    from scripts.swarm.keyspace import ROOT

    redis = Mock(spec=["run_step"])
    redis.run_step.return_value = [0, 7]
    monkeypatch.setattr(registry, "hives", lambda client: [{"id": "worker", "heartbeat_at": 123}])
    reading = reservation.LaunchSlots(redis).reserve_reading("codex:one", "next", 4, 1000, "old")
    assert reading == reservation.SlotReading(False, 7)
    redis.run_step.assert_called_once()
    body, keys = redis.run_step.call_args.args
    assert (body.__name__, keys) == ("reserve", (f"{ROOT}:launch-slots", f"{ROOT}:launch-slot:next"))
    assert body.__self__ == reservation._Launch(
        f"{ROOT}:launch-slots", ROOT, "codex:one", "next", 4, 1000, "old", {"worker": 123}
    )


@pytest.mark.feature("launch-slots-on-records")
@pytest.mark.parametrize(
    ("ask", "asked"),
    [
        (lambda slots: slots.reserve("codex:one", "next", 4, 1000), ("reserve", "codex:one", "next", 4, 1000)),
        (lambda slots: slots.reserve_reading("codex:one", "next", 4, 1000), ("reserve", "codex:one", "next", 4, 1000)),
        (lambda slots: slots.acknowledge("next"), ("ack", "", "next", 0, 45000)),
        (lambda slots: slots.acknowledge("next", "codex:one"), ("ack", "codex:one", "next", 0, 45000)),
        (lambda slots: slots.release("next"), ("release", "", "next", 0, 0)),
    ],
)
def test_each_launch_slot_call_passes_its_own_arguments_and_replaces_no_execution(
    monkeypatch: pytest.MonkeyPatch, ask: Callable[[reservation.LaunchSlots], object], asked: tuple[object, ...]
) -> None:
    from scripts.hive import registry
    from scripts.swarm.keyspace import ROOT

    redis = Mock(spec=["run_step"])
    redis.run_step.return_value = [1, 0]
    monkeypatch.setattr(registry, "hives", lambda client: [])
    assert ask(reservation.LaunchSlots(redis))
    redis.run_step.assert_called_once()
    body, keys = redis.run_step.call_args.args
    mode, *arguments = asked
    assert (body.__name__, keys) == (mode, (f"{ROOT}:launch-slots", f"{ROOT}:launch-slot:next"))
    assert body.__self__ == reservation._Launch(f"{ROOT}:launch-slots", ROOT, *arguments, "", {})


@pytest.mark.feature("launch-slots-on-records")
def test_a_launch_without_a_lifetime_is_refused_by_name() -> None:
    with pytest.raises(ValueError) as refused:
        reservation.LaunchSlots(Mock(spec=[])).reserve_reading("claude:one", "next", 1, 0)
    assert str(refused.value) == "invalid launch slot cap or lifetime"


class _Rows:
    """The commands of a launch step on plain texts: what one glance shows, what a read finds later and each write."""

    def __init__(self, now: int, glanced: dict[str, str], found: dict[str, str] | None = None) -> None:
        self.now, self.glanced, self.found = now, glanced, glanced if found is None else found
        self.listed = [key.rpartition(":")[2] for key in {**self.glanced, **self.found} if ":launch-slot:" in key]
        self.written = dict[str, dict[str, str]]()

    def now_ms(self) -> int:
        return self.now

    def smembers(self, _: str) -> list[str]:
        return [*self.listed]

    def glance(self, keys: list[str]) -> list[str | None]:
        return [self.glanced.get(key) for key in keys]

    def get(self, key: str) -> str | None:
        return self.found.get(key)

    def set(self, key: str, text: str, px: int) -> None:
        self.written[key] = json.loads(text)

    def sadd(self, _: str, execution: str) -> None:
        self.listed.append(execution)

    def srem(self, _: str, execution: str) -> None:
        self.listed.remove(execution)

    def delete(self, key: str) -> None:
        self.written[key] = {}


def _launch(previous: str = "", heartbeats: dict[str, int] | None = None) -> Any:
    return reservation._Launch("root:slots", "root", "claude:one", "next", 9, 1000, previous, heartbeats or {})


def _row(state: str) -> str:
    return json.dumps({"slot": "claude:one", "state": state})


@pytest.mark.feature("launch-slots-on-records")
def test_a_launch_step_answers_one_like_the_script_and_writes_a_live_row_once() -> None:
    key = "root:launch-slot:next"
    held = _Rows(1, {key: _row("reserved")})
    assert _launch().ack(held) == 1
    assert held.written == {key: {"slot": "claude:one", "state": "live"}}
    live = _Rows(1, {key: _row("live")})
    assert _launch().ack(live) == 1
    assert live.written == {}
    assert _launch().release(live) == 1
    assert live.written == {key: {"slot": "claude:one", "state": "exited"}}
    free = _Rows(1, {})
    assert _launch().reserve(free) == [1, 0]
    assert free.written == {key: {"slot": "claude:one", "state": "reserved"}}


@pytest.mark.feature("launch-slots-on-records")
@pytest.mark.parametrize(("now", "used"), [(90_000, 2), (90_001, 2), (90_002, 0)])
def test_a_hive_counts_from_its_first_heartbeat_until_ninety_seconds_after_it(now: int, used: int) -> None:
    reports = {
        "root:hive:never:sessions": json.dumps({"claude:one": 1}),
        "root:hive:first:sessions": json.dumps({"claude:one": 2}),
    }
    assert _launch(heartbeats={"never": 0, "first": 1}).reserve(_Rows(now, reports)) == [1, used]


@pytest.mark.feature("launch-slots-on-records")
@pytest.mark.parametrize("glanced", [None, "reserved"])
def test_a_row_that_came_alive_after_the_glance_still_counts_and_stays(glanced: str | None) -> None:
    key = "root:launch-slot:other"
    rows = _Rows(1, {key: _row(glanced)} if glanced else {}, {key: _row("live")})
    assert _launch(previous="other" if glanced else "").reserve(rows) == [1, 1]
    assert rows.listed == ["other", "next"]
    assert key not in rows.written


@pytest.mark.feature("launch-slots-on-records")
def test_counts_drops_an_expired_execution_and_goes_on_to_the_next() -> None:
    from scripts.swarm.keyspace import ROOT

    redis = Mock(spec=["smembers", "get", "srem"])
    redis.smembers.return_value = ["gone", "held"]
    redis.get.side_effect = {f"{ROOT}:launch-slot:held": _row("live")}.get
    assert reservation.LaunchSlots(redis).counts() == {"claude:one": 1}
    redis.srem.assert_called_once_with(f"{ROOT}:launch-slots", "gone")


@pytest.mark.feature("launch-slots-on-records")
def test_a_hive_without_a_report_of_executions_does_not_stop_the_refresh_of_the_next(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts.hive import registry
    from scripts.swarm.store import RedisStore

    monkeypatch.setattr(
        registry, "hives", lambda client: [{"id": name, "heartbeat_at": 1000} for name in ("silent", "old", "full")]
    )
    monkeypatch.setattr(RedisStore, "slugs", lambda self: ["sw"])
    monkeypatch.setattr(RedisStore, "agents", lambda self, slug: [SimpleNamespace(execution_id="e1", hive="full")])
    refreshed = list[list[str]]()
    monkeypatch.setattr(
        reservation.LaunchSlots, "refresh", lambda self, executions, ttl_ms: refreshed.append(executions)
    )
    redis = Mock(spec=["get"])
    redis.get.side_effect = {
        f"{registry.key('old')}:sessions": json.dumps({"claude:one": 1}),
        f"{registry.key('full')}:sessions": json.dumps({"_executions": {"claude:one": ["e1"]}}),
    }.get
    reservation.LaunchSlots(redis).refresh_reported(1000)
    assert refreshed == [[], [], ["e1"]]


def test_primary_login_reads_the_first_entry_of_the_order_setting(monkeypatch):
    monkeypatch.setenv("AGENTIHOOKS_MASTER_LOGIN_ORDER", "nestor.colt@gmail.com,thecloudclockwork@gmail.com")
    assert reservation.primary_login() == "nestor_coltatgmail_com"
    monkeypatch.delenv("AGENTIHOOKS_MASTER_LOGIN_ORDER", raising=False)
    assert reservation.primary_login() == ""


def test_primary_reserve_pct_reads_the_setting_and_falls_back_on_nonsense():
    assert reservation.primary_reserve_pct({}) == 2.0
    assert reservation.primary_reserve_pct({reservation.PRIMARY_RESERVE_ENV: "35"}) == 35.0
    assert reservation.primary_reserve_pct({reservation.PRIMARY_RESERVE_ENV: "nonsense"}) == 2.0


def test_primary_reserved_follows_the_configured_threshold(monkeypatch):
    monkeypatch.setattr(reservation, "primary_login", lambda: "main")
    assert reservation.primary_reserved("main", 2.0, {}) is True
    assert reservation.primary_reserved("main", 2.1, {}) is False
    custom = {reservation.PRIMARY_RESERVE_ENV: "35"}
    assert reservation.primary_reserved("main", 21.0, custom) is True
    assert reservation.primary_reserved("main", 21.0, {}) is False


@pytest.mark.feature("master-primary-login-reserve-2pct")
def test_primary_reserved_holds_room_until_2_percent_of_the_week_is_left(monkeypatch):
    monkeypatch.setattr(reservation, "primary_login", lambda: "main")
    assert reservation.primary_reserved("main", 10.0, {}) is False
    assert reservation.primary_reserved("main", 2.0, {}) is True


def test_primary_reserved_matches_account_names_across_separators_and_ignores_others(monkeypatch):
    monkeypatch.setattr(reservation, "primary_login", lambda: "nestor_coltatgmail_com")
    assert reservation.primary_reserved("nestor-coltatgmail-com", 2.0, {}) is True
    assert reservation.primary_reserved("other_account", 2.0, {}) is False
    assert reservation.primary_reserved("nestor_coltatgmail_com", None, {}) is False


def test_primary_reserved_is_false_with_no_primary_login_configured(monkeypatch):
    monkeypatch.setattr(reservation, "primary_login", lambda: "")
    assert reservation.primary_reserved("main", 0.0, {}) is False


def test_primary_login_ceiling_is_the_complement_of_the_reserve(monkeypatch):
    monkeypatch.setattr(reservation, "primary_login", lambda: "main")
    assert reservation.primary_login_ceiling("main", {}) == 98.0
    assert reservation.primary_login_ceiling("other", {}) is None
    monkeypatch.setattr(reservation, "primary_login", lambda: "")
    assert reservation.primary_login_ceiling("main", {}) is None


@pytest.mark.feature("master-floor-agrees-with-handoff-week-line")
def test_master_week_floor_widens_to_the_hooks_handoff_line(monkeypatch: pytest.MonkeyPatch) -> None:
    from hooks import config as hooks_config

    assert reservation.master_week_floor({}) == 2.0
    monkeypatch.setattr(hooks_config, "QUOTA_HANDOFF_WEEK_PCT", 97.0)
    assert reservation.master_week_floor({}) == 3.0
    monkeypatch.setattr(reservation, "primary_reserve_pct", lambda environ: 8.0)
    assert reservation.master_week_floor({}) == 8.0


@pytest.mark.feature("master-floor-agrees-with-handoff-week-line")
def test_primary_reserved_widens_at_the_hooks_handoff_week_line(monkeypatch: pytest.MonkeyPatch) -> None:
    from hooks import config as hooks_config

    monkeypatch.setattr(reservation, "primary_login", lambda: "main")
    monkeypatch.setattr(hooks_config, "QUOTA_HANDOFF_WEEK_PCT", 97.0)
    assert reservation.primary_reserved("main", 3.0, {}) is True
    assert reservation.primary_reserved("main", 3.1, {}) is False
