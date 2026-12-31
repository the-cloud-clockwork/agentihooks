from unittest.mock import patch

import pytest

from scripts.feature_checks import unseen_account_ends_no_expert as probe
from scripts.swarm import live_binding, master_start


@pytest.mark.parametrize("account", [None, ""])
@pytest.mark.parametrize("hive,beat_hive", [("", ""), ("home", "home"), ("home", "")])
@pytest.mark.parametrize("age", [1, 119_999])
@pytest.mark.feature("unseen-account-ends-no-expert")
def test_fresh_expert_keeps_its_execution_when_account_was_not_observed(
    account: str | None, hive: str, beat_hive: str, age: int
) -> None:
    played = probe.play(account, age, hive, beat_hive)
    assert played.kept
    assert played.actions == []
    assert played.report["state"] == "matching"
    assert played.report["differences"] == {}
    assert played.report["unobserved"]["account"] == "assigned"


@pytest.mark.parametrize("hive,beat_hive", [("", ""), ("home", "home"), ("home", "")])
@pytest.mark.feature("unseen-account-ends-no-expert")
def test_observed_different_account_still_retires_a_fresh_expert(hive: str, beat_hive: str) -> None:
    played = probe.play("different", 1, hive, beat_hive)
    assert played.retired
    assert any("retired" in action and "account" in action for action in played.actions)
    assert played.report["differences"]["account"] == {"expected": "assigned", "actual": "different"}


@pytest.mark.parametrize("account", [None, ""])
@pytest.mark.parametrize("age", [None, 120_000, 120_001])
@pytest.mark.feature("unseen-account-ends-no-expert")
def test_unobserved_account_uses_existing_recovery_without_a_fresh_beat(account: str | None, age: int | None) -> None:
    played = probe.play(account, age)
    assert played.retired
    assert "account" in played.report["differences"]


@pytest.mark.feature("unseen-account-ends-no-expert")
def test_fresh_beat_keeps_missing_environment_and_absent_process_failures() -> None:
    environment = probe.play("", 1, changes={"home": "", "profile": "", "hooks": False})
    assert environment.retired
    assert set(environment.report["differences"]) >= {"home", "profile", "hooks"}
    assert environment.report["differences"]["home"]["actual"] == ""
    process = probe.play("", 1, changes={"process": False})
    assert process.retired
    assert process.report["differences"]["process"]["actual"] is False


@pytest.mark.feature("unseen-account-ends-no-expert")
def test_registered_fresh_check_plays_the_verification_contract() -> None:
    from scripts.feature_checks.registered.unseen_account_ends_no_expert import check

    assert check()


@pytest.mark.feature("unseen-account-ends-no-expert")
def test_fresh_check_detects_ignoring_the_own_hook_beat() -> None:
    with patch.object(master_start, "beat_at", return_value=0):
        assert not probe.check()


@pytest.mark.feature("unseen-account-ends-no-expert")
def test_fresh_check_detects_suppressing_an_observed_contradiction() -> None:
    with patch.object(live_binding, "_same", return_value=True):
        assert not probe.check()
