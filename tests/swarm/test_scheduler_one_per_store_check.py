"""The fresh session check of the one scheduler per store answers no once one of its three parts is lost."""

from contextlib import nullcontext

import pytest

from hooks.lifecycle import timer
from scripts.feature_checks import scheduler_one_per_store
from scripts.scheduler import service
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("scheduler-one-per-machine-store")
def test_the_registered_check_passes_on_the_code_as_it_is() -> None:
    assert fresh_proof.CHECKS["scheduler-one-per-store"] is scheduler_one_per_store.one_runs
    assert scheduler_one_per_store.one_runs() is True


@pytest.mark.feature("scheduler-one-per-machine-store")
def test_the_check_fails_once_a_worktree_counts_as_installed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(service, "installed", lambda: True)
    assert scheduler_one_per_store.one_runs() is False


@pytest.mark.feature("scheduler-one-per-machine-store")
def test_the_check_fails_once_the_store_has_no_lock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(service, "store_lock", lambda *_args: nullcontext())
    assert scheduler_one_per_store.one_runs() is False


@pytest.mark.feature("scheduler-one-per-machine-store")
def test_the_check_fails_once_a_private_install_counts_as_the_own_one(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(timer, "_live_home", lambda: True)
    assert scheduler_one_per_store.one_runs() is False
