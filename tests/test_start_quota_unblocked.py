from contextlib import nullcontext
from pathlib import Path

import pytest

from scripts import claude_quota_balancer as balancer
from scripts.feature_checks import start_quota_unblocked
from scripts.feature_checks.registered import start_quota_unblocked as registered
from scripts.routing import master_account

pytestmark = pytest.mark.unit


@pytest.mark.feature("quota-probe-blocks-no-reader")
def test_the_fresh_session_check_holds_on_the_installed_code() -> None:
    assert registered.check() is True


@pytest.mark.feature("quota-probe-blocks-no-reader")
def test_the_check_fails_once_a_reader_waits_for_the_probe(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(start_quota_unblocked, "WAIT_S", 0.2)
    read = balancer.cached_observations

    def behind_the_probe(*, cache_file: Path) -> list[tuple[float, balancer.ProbeResult]]:
        with balancer._probe_lock(cache_file):
            return read(cache_file=cache_file)

    monkeypatch.setattr(balancer, "cached_observations", behind_the_probe)

    assert start_quota_unblocked.kept() is False


@pytest.mark.feature("hive-start-quota-one-read")
def test_the_check_fails_once_the_live_masters_are_looked_up_for_each_harness(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(master_account, "one_reading", nullcontext)

    assert start_quota_unblocked.kept() is False
