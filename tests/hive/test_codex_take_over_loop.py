from unittest.mock import Mock

import pytest

from hooks.lifecycle import codex_take_over_kick
from scripts.hive import daemon


@pytest.mark.feature("codex-newer-login-taken-over")
def test_every_round_of_the_hive_loop_asks_for_a_newer_codex_login(monkeypatch: pytest.MonkeyPatch) -> None:
    asked, connection = Mock(return_value=False), object()
    monkeypatch.delenv("HIVE_READY_FILE", raising=False)
    monkeypatch.setattr(codex_take_over_kick, "kick", asked)
    monkeypatch.setattr(daemon, "revision", lambda root: "loaded")
    monkeypatch.setattr(daemon.dispatch, "busy", lambda: False)
    monkeypatch.setattr(daemon, "hive_id", lambda: "root")
    monkeypatch.setattr(daemon, "beat", lambda redis, hive: None)
    monkeypatch.setattr(daemon.quota_refresh, "refresh", lambda environ: None)
    monkeypatch.setattr(daemon.quota_refresh, "start", lambda environ, worker, attempted_at: (None, attempted_at))
    monkeypatch.setattr(daemon.github_app_cli, "renew", lambda renewed, now: renewed)
    monkeypatch.setattr(daemon.bundle_refresh, "refresh", lambda last, now, environ: last)
    monkeypatch.setattr(daemon, "scheduled_wait", Mock(side_effect=[None, KeyboardInterrupt]))
    with pytest.raises(KeyboardInterrupt):
        daemon.run(Mock(return_value=(connection, connection)))
    assert asked.call_count == 2
