import pytest

from scripts.feature_checks import unreported_start


@pytest.mark.feature("unreported-start-keeps-its-claim")
def test_the_unreported_start_check_fails_once_the_controllers_own_home_is_expected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts.hive import reports
    from scripts.swarm import fresh_proof

    assert fresh_proof.CHECKS["unreported-start-kept"] is unreported_start.kept
    assert unreported_start.kept()
    monkeypatch.setattr(reports, "admitted", lambda agent: "")
    assert not unreported_start.kept()
