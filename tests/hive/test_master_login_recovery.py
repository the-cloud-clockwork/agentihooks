import json
import os
import threading
from collections.abc import Callable
from typing import Any
from unittest.mock import Mock

import pytest

from scripts import master_claude_login, master_logins, openbao_kv
from scripts.hive import config, daemon, registry
from scripts.hive import master_login_recovery as recovery
from scripts.hive.bundle_origin import SETTINGS_PATH

REAL_SETTINGS = config._settings


@pytest.fixture(autouse=True)
def isolated_recovery(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(recovery, "_snapshot", (0.0, {}))
    monkeypatch.setattr(config, "_settings", lambda environ, home, state: [])


@pytest.mark.feature("hive-recovery-master-logins")
def test_a_hive_offers_a_recovery_only_login_without_restoring_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import fakeredis

    redis = fakeredis.FakeRedis(server=fakeredis.FakeServer(), decode_responses=True)
    connection = object()
    monkeypatch.setattr(daemon, "fill_operator_env", lambda: None)
    monkeypatch.setattr(daemon, "carry_lab", lambda environ: None)
    monkeypatch.setattr(daemon, "_keep_helpers", lambda helpers, args: None)
    monkeypatch.setattr(daemon, "hive_id", lambda: "machine")
    monkeypatch.setattr(daemon, "timer_state", lambda waiter: waiter)
    clock = [0.0]

    def wait(*args: Any, **kwargs: Any) -> None:
        if clock[0]:
            raise KeyboardInterrupt
        clock[0] = recovery.RETRY_SECONDS + 40.0

    monkeypatch.setattr(daemon, "scheduled_wait", wait)
    monkeypatch.setattr(recovery, "monotonic", lambda: clock[0])
    monkeypatch.setattr(daemon.quota_refresh, "refresh", lambda environ: None)
    monkeypatch.setattr(daemon.quota_refresh, "start", lambda environ, worker, attempted_at: (worker, attempted_at))
    monkeypatch.setattr(daemon.github_app_cli, "renew", lambda renewed, now: renewed)
    monkeypatch.setattr(daemon.bundle_refresh, "refresh", lambda bundled, now, environ: bundled)
    monkeypatch.setattr(
        daemon, "observe", lambda **kwargs: {"slots": [], "interactive": {}, "repos": [], "sessions": {}, "quota": {}}
    )
    monkeypatch.setattr(master_claude_login, "unusable", lambda: "")
    monkeypatch.setattr(master_claude_login, "logins", lambda: {})
    monkeypatch.setattr(master_claude_login, "signed_in", lambda: "")
    monkeypatch.setattr(master_claude_login, "numbers", lambda: range(1, 4))
    monkeypatch.setattr(master_claude_login, "failed", lambda number: False)
    monkeypatch.setattr(master_claude_login, "preferred", lambda: {})
    monkeypatch.setattr(master_claude_login, "slot", lambda: 1)
    monkeypatch.setattr(master_logins, "usage", lambda account, now: (0.0, 5.0, now))
    monkeypatch.setattr(openbao_kv, "from_env", lambda environ: connection if environ is os.environ else None)
    copy = {"grant": "synthetic-grant", "account": json.dumps({"emailAddress": "master@example.com"})}
    monkeypatch.setattr(master_claude_login, "stored", lambda bao, number: copy if number == 2 else {})
    restore = Mock(side_effect=AssertionError("inventory restored a login"))
    claim = Mock(side_effect=AssertionError("inventory claimed a login"))
    monkeypatch.setattr(master_claude_login, "restore", restore)
    monkeypatch.setattr(master_claude_login, "_claim", claim)

    readers: list[Callable[..., Any]] = []

    def thread(*, target: Callable[..., Any], args: tuple[Any, ...], daemon: bool) -> Mock:
        readers.append(target)
        worker = Mock()
        worker.start.side_effect = lambda: target(*args)
        worker.is_alive.return_value = True
        return worker

    from types import SimpleNamespace

    monkeypatch.setattr(recovery, "threading", SimpleNamespace(Thread=thread))
    with pytest.raises(KeyboardInterrupt):
        daemon.run(lambda: (redis, redis))
    home = master_claude_login.home(2)
    snapshot = config.snapshot({"OPENBAO_TOKEN": "synthetic-token"}, home, home / "state", [])
    assert snapshot["openbao"] == ["address=missing", "token=present"]
    assert "synthetic-token" not in json.dumps(snapshot)
    assert readers == [recovery.refresh]
    record = registry.show(redis, "machine")
    assert record is not None
    assert record["master_logins"] == [
        {"harness": "claude", "account": "masteratexample_com", "slot": 2, "week_left": 95.0}
    ]
    assert record["master_login"] == {"claude": "masteratexample_com"}
    assert record["master_login_enabled"] == "yes"
    assert not master_claude_login.home(2).exists()
    restore.assert_not_called()
    claim.assert_not_called()


@pytest.mark.feature("hive-recovery-master-logins")
def test_recovery_inventory_requires_a_grant_and_an_account(monkeypatch: pytest.MonkeyPatch) -> None:
    copies = {
        1: {"grant": "synthetic", "account": json.dumps({"emailAddress": "one@example.com"})},
        2: {"account": json.dumps({"emailAddress": "two@example.com"})},
        3: {"grant": "synthetic"},
        4: {"grant": "synthetic", "account": json.dumps({"emailAddress": "four@example.com"})},
    }
    reader = Mock(side_effect=lambda bao, number: copies.get(number, {}))
    monkeypatch.setattr(openbao_kv, "from_env", lambda environ: object())
    monkeypatch.setattr(master_claude_login, "unusable", lambda: "")
    monkeypatch.setattr(master_claude_login, "numbers", lambda: range(1, 6))
    monkeypatch.setattr(master_claude_login, "stored", reader)
    monkeypatch.setattr(recovery, "monotonic", lambda: 10.0)
    recovery.refresh({})
    assert recovery.logins(10.0) == {1: "oneatexample_com", 4: "fouratexample_com"}
    assert recovery.logins(309.9) == {1: "oneatexample_com", 4: "fouratexample_com"}
    assert recovery.logins(310.0) == {}
    assert [call.args[1] for call in reader.call_args_list] == [1, 2, 3, 4, 5]


@pytest.mark.feature("hive-recovery-master-logins")
def test_recovery_reads_through_the_hive_store_with_each_slot(monkeypatch: pytest.MonkeyPatch) -> None:
    environ, bao, copy = {"OPENBAO": "configured"}, object(), {"grant": "synthetic"}
    stored = Mock(return_value=copy)
    account = Mock(return_value="remote")
    factory = Mock()
    monkeypatch.setattr(openbao_kv, "from_env", lambda given: bao if given is environ else None)
    monkeypatch.setattr(master_claude_login, "unusable", lambda: "")
    monkeypatch.setattr(master_claude_login, "numbers", lambda: [3])
    monkeypatch.setattr(master_claude_login, "stored", stored)
    monkeypatch.setattr(master_claude_login, "login_account", account)
    monkeypatch.setattr(recovery.threading, "Thread", factory)
    recovery.refresh(environ)
    assert recovery.logins() == {3: "remote"}
    stored.assert_called_once_with(bao, 3)
    account.assert_called_once_with(3, copy)
    assert recovery.start(environ, None, -60.0, 0.0) == (factory.return_value, 0.0)
    factory.assert_called_once_with(target=recovery.refresh, args=(environ,), daemon=True)
    assert recovery.start({}, None, -60.0, 0.0) == (None, -60.0)


@pytest.mark.feature("hive-recovery-master-logins")
@pytest.mark.parametrize(("configured", "disabled"), [(False, ""), (True, "disabled")])
def test_unavailable_or_disabled_recovery_does_not_read_records(
    monkeypatch: pytest.MonkeyPatch, configured: bool, disabled: str
) -> None:
    reader = Mock(side_effect=AssertionError("unexpected recovery read"))
    monkeypatch.setattr(openbao_kv, "from_env", lambda environ: object() if configured else None)
    monkeypatch.setattr(master_claude_login, "unusable", lambda: disabled)
    monkeypatch.setattr(master_claude_login, "stored", reader)
    monkeypatch.setattr(recovery, "_snapshot", (10.0, {1: "old"}))
    recovery.refresh({})
    assert recovery.logins() == {}
    assert recovery.start({}, None, -60.0, 100.0) == (None, -60.0)
    reader.assert_not_called()


@pytest.mark.feature("hive-recovery-master-logins")
@pytest.mark.parametrize(("now", "expected"), [(309.9, {2: "remote"}), (310.0, {}), (311.0, {})])
def test_recovery_identities_expire_and_callers_cannot_change_the_cache(
    monkeypatch: pytest.MonkeyPatch, now: float, expected: dict[int, str]
) -> None:
    monkeypatch.setattr(recovery, "_snapshot", (10.0, {2: "remote"}))
    result = recovery.logins(now)
    assert result == expected
    result[3] = "changed"
    assert recovery.logins(now) == expected


@pytest.mark.feature("hive-recovery-master-logins")
@pytest.mark.parametrize("disabled", [False, True])
def test_local_logins_override_recovery_metadata_and_disabled_inventory_stays_empty(
    monkeypatch: pytest.MonkeyPatch, disabled: bool
) -> None:
    monkeypatch.setattr(recovery, "_snapshot", (10.0, {1: "old", 2: "remote"}))
    monkeypatch.setattr(recovery, "monotonic", lambda: 10.0)
    monkeypatch.setattr(master_claude_login, "logins", lambda: {1: "local", 3: "third"})
    monkeypatch.setattr(master_claude_login, "unusable", lambda: "disabled" if disabled else "")
    monkeypatch.setattr(master_claude_login, "failed", lambda number: False)
    monkeypatch.setattr(master_claude_login, "preferred", lambda: {})
    monkeypatch.setattr(master_claude_login, "slot", lambda: 1)
    monkeypatch.setattr(master_logins, "usage", lambda account, now: (0.0, 5.0, now))
    assert daemon._master_login_inventory() == (
        []
        if disabled
        else [
            {"harness": "claude", "account": "local", "slot": 1, "week_left": 95.0},
            {"harness": "claude", "account": "remote", "slot": 2, "week_left": 95.0},
            {"harness": "claude", "account": "third", "slot": 3, "week_left": 95.0},
        ]
    )


@pytest.mark.feature("hive-recovery-master-logins")
def test_a_failed_recovery_read_preserves_local_inventory(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(openbao_kv, "from_env", lambda environ: object())
    monkeypatch.setattr(openbao_kv, "read", Mock(side_effect=openbao_kv.OpenBaoError(503, "unavailable")))
    monkeypatch.setattr(master_claude_login, "unusable", lambda: "")
    monkeypatch.setattr(master_claude_login, "numbers", lambda: range(1, 3))
    monkeypatch.setattr(master_claude_login, "logins", lambda: {1: "local"})
    monkeypatch.setattr(master_claude_login, "failed", lambda number: False)
    monkeypatch.setattr(master_claude_login, "preferred", lambda: {})
    monkeypatch.setattr(master_claude_login, "slot", lambda: 1)
    monkeypatch.setattr(master_logins, "usage", lambda account, now: (0.0, 5.0, now))
    recovery.refresh({})
    assert recovery.logins() == {}
    assert daemon._master_login_inventory() == [{"harness": "claude", "account": "local", "slot": 1, "week_left": 95.0}]


@pytest.mark.feature("hive-recovery-master-logins")
def test_recovery_refresh_retries_only_after_its_interval(monkeypatch: pytest.MonkeyPatch) -> None:
    worker = Mock()
    worker.is_alive.return_value = False
    factory = Mock(return_value=worker)
    monkeypatch.setattr(recovery.threading, "Thread", factory)
    monkeypatch.setattr(master_claude_login, "unusable", lambda: "")
    monkeypatch.setattr(openbao_kv, "from_env", lambda environ: object())
    assert recovery.start({}, None, 100.0, 159.9) == (None, 100.0)
    factory.assert_not_called()
    monkeypatch.setattr(recovery, "monotonic", lambda: 160.0)
    assert recovery.start({}, worker, 100.0) == (worker, 160.0)
    factory.assert_called_once_with(target=recovery.refresh, args=({},), daemon=True)
    worker.start.assert_called_once()


@pytest.mark.feature("hive-recovery-master-logins")
def test_a_blocked_recovery_reader_does_not_hold_heartbeat_or_start_another_reader(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    entered, release, started = threading.Event(), threading.Event(), threading.Event()
    launches: list[tuple[threading.Thread | None, float]] = []
    import fakeredis

    redis = fakeredis.FakeRedis(server=fakeredis.FakeServer(), decode_responses=True)
    catalog_reads: list[str] = []

    def unavailable_catalog(bao: object, path: str) -> tuple[dict[str, str], int]:
        catalog_reads.append(path)
        raise openbao_kv.OpenBaoError(0, "connection refused")

    monkeypatch.setattr(config, "_settings", REAL_SETTINGS)
    monkeypatch.setattr(config, "_deps", lambda: [])
    monkeypatch.setattr(openbao_kv, "read", unavailable_catalog)
    monkeypatch.setattr(openbao_kv, "from_env", lambda environ: object())
    monkeypatch.setattr(master_claude_login, "unusable", lambda: "")
    monkeypatch.setattr(master_claude_login, "numbers", lambda: range(1, 3))
    monkeypatch.setattr(master_claude_login, "logins", lambda: {1: "local"})
    monkeypatch.setattr(master_claude_login, "failed", lambda number: False)
    monkeypatch.setattr(master_claude_login, "preferred", lambda: {})
    monkeypatch.setattr(master_claude_login, "slot", lambda: 1)
    monkeypatch.setattr(master_logins, "usage", lambda account, now: (0.0, 5.0, now))
    monkeypatch.setattr(
        daemon, "observe", lambda **kwargs: {"slots": [], "interactive": {}, "repos": [], "sessions": {}, "quota": {}}
    )

    def read(bao: Any, number: int) -> dict[str, str]:
        entered.set()
        release.wait()
        return (
            {"grant": "synthetic", "account": json.dumps({"emailAddress": "remote@example.com"})} if number == 2 else {}
        )

    def launch() -> None:
        launches.append(recovery.start({}, None, -60.0, 100.0))
        started.set()

    monkeypatch.setattr(master_claude_login, "stored", read)
    caller = threading.Thread(target=launch)
    caller.start()
    try:
        assert entered.wait(10)
        assert started.wait(10)
        worker, attempted_at = launches[0]
        assert worker is not None
        assert recovery.start({}, worker, attempted_at, 200.0) == (worker, attempted_at)
        daemon.beat(redis, "machine")
        record = registry.show(redis, "machine")
        assert record is not None
        assert record["master_logins"] == [{"harness": "claude", "account": "local", "slot": 1, "week_left": 95.0}]
        assert catalog_reads == [SETTINGS_PATH]
        assert config.read(redis, "machine") is None
    finally:
        release.set()
        caller.join(10)
        for worker, _ in launches:
            if worker is not None:
                worker.join(10)
    assert not caller.is_alive()
    assert launches[0][0] is not None and not launches[0][0].is_alive()
    assert recovery.logins() == {2: "remoteatexample_com"}
