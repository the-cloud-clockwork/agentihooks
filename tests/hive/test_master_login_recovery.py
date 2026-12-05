import json
from collections.abc import Callable
from typing import Any
from unittest.mock import Mock

import fakeredis
import pytest

from scripts import master_claude_login, master_logins, openbao_kv
from scripts.hive import daemon, registry


@pytest.mark.feature("hive-recovery-master-logins")
def test_a_hive_offers_a_recovery_only_login_without_restoring_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    redis = fakeredis.FakeRedis(server=fakeredis.FakeServer(), decode_responses=True)
    connection = object()
    monkeypatch.setattr(daemon, "fill_operator_env", lambda: None)
    monkeypatch.setattr(daemon, "carry_lab", lambda environ: None)
    monkeypatch.setattr(daemon, "_keep_helpers", lambda helpers, args: None)
    monkeypatch.setattr(daemon, "hive_id", lambda: "machine")
    monkeypatch.setattr(daemon, "timer_state", lambda waiter: waiter)
    monkeypatch.setattr(daemon, "scheduled_wait", Mock(side_effect=KeyboardInterrupt))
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
    monkeypatch.setattr(openbao_kv, "from_env", lambda environ: connection)
    recovery = {"grant": "synthetic-grant", "account": json.dumps({"emailAddress": "master@example.com"})}
    monkeypatch.setattr(master_claude_login, "stored", lambda bao, number: recovery if number == 2 else {})
    restore = Mock(side_effect=AssertionError("inventory restored a login"))
    claim = Mock(side_effect=AssertionError("inventory claimed a login"))
    monkeypatch.setattr(master_claude_login, "restore", restore)
    monkeypatch.setattr(master_claude_login, "_claim", claim)

    def thread(*, target: Callable[..., Any], args: tuple[Any, ...], daemon: bool) -> Mock:
        worker = Mock()
        worker.start.side_effect = lambda: target(*args)
        worker.is_alive.return_value = False
        return worker

    monkeypatch.setattr(daemon.threading, "Thread", thread)
    with pytest.raises(KeyboardInterrupt):
        daemon.run(lambda: (redis, redis))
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
