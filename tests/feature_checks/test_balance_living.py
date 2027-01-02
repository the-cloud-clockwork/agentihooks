"""The fresh session check of the balance table holds on this code and fails once a dead record counts again."""

import pytest

from hooks.context import account_sessions
from scripts import agents_quota
from scripts.feature_checks import balance_living
from scripts.swarm import fresh_proof

pytestmark = [pytest.mark.unit, pytest.mark.feature("codex-count-living-servers")]


def test_the_check_fails_once_dead_records_or_dead_logins_show_again(monkeypatch: pytest.MonkeyPatch) -> None:
    check = fresh_proof.CHECKS["balance-shows-the-living"]
    assert check is balance_living.living
    assert check() is True
    with monkeypatch.context() as patched:
        patched.setattr(account_sessions, "_may_run_here", lambda record, host: True)
        assert check() is False
    monkeypatch.setattr(agents_quota, "_gone", lambda account, environ, now: False)
    assert check() is False
