import pytest

from scripts.feature_checks import worker_exact_profile
from scripts.feature_checks.registered import worker_exact_profile as registered
from scripts.swarm import fresh_proof


@pytest.mark.feature("hive-worker-exact-profile")
def test_fresh_check_asks_the_installed_package() -> None:
    assert fresh_proof.CHECKS["worker-exact-profile"] is registered.check is worker_exact_profile.read
    assert registered.check() is True


@pytest.mark.feature("hive-worker-exact-profile")
def test_fresh_check_refuses_an_installed_policy_that_retains_the_previous_link(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    regression = (
        "from argparse import Namespace\n"
        "from scripts import init_profiles\n"
        "original = init_profiles.select\n"
        "init_profiles.select = lambda args, profile, previous, state: "
        "original(Namespace(exact_profile=False), profile, previous, state)\n"
    )
    monkeypatch.setattr(worker_exact_profile, "PLAY", regression + worker_exact_profile.PLAY)
    assert registered.check() is False
