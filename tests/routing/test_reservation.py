from pathlib import Path
from unittest.mock import Mock

import pytest
from redis.exceptions import ConnectionError

from scripts.routing import reservation
from scripts.routing.master_account import MasterAccount


@pytest.mark.feature("worker-master-slot-gate")
@pytest.mark.parametrize("masters", [0, 1, 3])
@pytest.mark.parametrize(("week_used", "closed"), [(29.0, False), (30.0, True), (99.0, True), (None, False)])
def test_reservation_uses_one_weekly_line(masters: int, week_used: float | None, closed: bool) -> None:
    held = reservation.Reservation("claude", "slot", masters)
    assert held.ceiling == 30.0
    assert held.closes("slot", week_used) is closed
    assert not held.closes("other", week_used)
    assert held.reason == reservation.WORKER_REASON
    assert reservation.ceiling(masters) == 30.0
    assert reservation.reached(week_used, masters) is closed
    assert reservation.reason(masters) == reservation.WORKER_REASON


@pytest.mark.feature("worker-master-slot-gate")
@pytest.mark.parametrize(("week_left", "closed"), [(71.0, False), (70.0, True), (0.0, True), (None, True)])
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
def test_slot_gate_lists_all_login_slots_without_master_reads(monkeypatch: pytest.MonkeyPatch) -> None:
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
@pytest.mark.parametrize("error", [OSError, ConnectionError])
def test_slot_gate_handles_an_unreadable_login_list(monkeypatch: pytest.MonkeyPatch, error: type[Exception]) -> None:
    monkeypatch.setattr(reservation.master_account, "load_logins", Mock(side_effect=error("unreachable")))
    gate = reservation.slot_gate("claude", {})
    assert gate.closes("any-subscription", 100.0)
    assert gate.closes("any-subscription", None)
    assert gate.closes_row("claude", "subscription", "any-subscription", 100.0)
    assert not gate.closes_row("codex", "subscription", "any-subscription", 0.0)
    assert not gate.closes_row("claude", "api", "any-subscription", 0.0)
    assert "master login list unavailable" in gate.reason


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


def test_current_ignores_master_counts_and_store_reads(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(reservation.master_account, "load", lambda env: {"claude": MasterAccount("claude", "slot")})
    store = Mock(side_effect=AssertionError("master store"))
    held = reservation.current("claude", {}, store_of=store, proc=tmp_path)
    assert held == reservation.Reservation("claude", "slot", 0)
    assert held.closes("slot", 30.0)
    assert reservation.current("codex", {}) is None
    store.assert_not_called()


@pytest.mark.parametrize("error", [OSError, ConnectionError])
def test_current_survives_an_unreadable_declaration(monkeypatch: pytest.MonkeyPatch, error: type[Exception]) -> None:
    monkeypatch.setattr(reservation.master_account, "load", Mock(side_effect=error("unreachable")))
    assert reservation.current("claude", {}) is None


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


def test_only_workers_are_held_by_the_reservation(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        reservation, "other_logins", lambda harness, env: (reservation.Reservation(harness, "slot", 0),)
    )
    assert reservation.other_logins_for_worker("claude", {"AGENTIHOOKS_AGENT_NAME": "master@1"}) == ()
    assert reservation.other_logins_for_worker("codex", {}) == (reservation.Reservation("codex", "slot", 0),)


def test_launch_slot_reading_keeps_the_exact_decision_arguments(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.hive import registry
    from scripts.swarm.keyspace import ROOT

    redis = Mock()
    redis.eval.return_value = [0, 7]
    monkeypatch.setattr(registry, "hives", lambda client: [{"id": "worker", "heartbeat_at": 123}])
    reading = reservation.LaunchSlots(redis).reserve_reading("codex:one", "next", 4, 1000, "old")
    assert reading == reservation.SlotReading(False, 7)
    redis.eval.assert_called_once_with(
        reservation._LAUNCH,
        3,
        f"{ROOT}:launch-slots",
        f"{ROOT}:launch-slot:next",
        registry.INDEX,
        "reserve",
        "codex:one",
        "next",
        4,
        1000,
        ROOT,
        "old",
        '{"worker": 123}',
    )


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
