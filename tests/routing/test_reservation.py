from pathlib import Path

import pytest

from scripts.routing import reservation


def _process(proc: Path, pid: int, argv: list[str], env: dict[str, str], comm: str) -> None:
    root = proc / str(pid)
    root.mkdir(parents=True)
    (root / "cmdline").write_bytes(b"\0".join(part.encode() for part in argv) + b"\0")
    (root / "environ").write_bytes(b"\0".join(f"{k}={v}".encode() for k, v in env.items()) + b"\0")
    (root / "comm").write_text(comm + "\n")
    (root / "stat").write_text(f"{pid} ({comm}) S 1 1 1 0 -1\n")


def test_interactive_sessions_count_the_slug_marker(tmp_path):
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


def test_interactive_sessions_skip_non_process_entries(tmp_path):
    _process(tmp_path, 10, ["claude"], {"AH_ROUTE_INTERACTIVE_main": "1"}, "claude")
    (tmp_path / "self").mkdir()
    (tmp_path / "self" / "environ").write_bytes(b"AH_ROUTE_INTERACTIVE_main=1\0")
    assert reservation.interactive_sessions("claude", "main", tmp_path) == 1


def test_launch_slot_reading_keeps_the_exact_decision_arguments(monkeypatch):
    from unittest.mock import Mock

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
