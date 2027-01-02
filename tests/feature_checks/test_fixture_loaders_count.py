"""The session check of the close on fixture loaders holds on the code as it is and fails once a side is taken back."""

import pytest

from scripts.feature_checks import fixture_loaders_count
from scripts.swarm import fresh_proof, tests_only_proof

pytestmark = [pytest.mark.unit, pytest.mark.feature("close-counts-fixture-loaders")]


@pytest.mark.parametrize("counts", [False, True], ids=["no-loader-counts", "every-loader-counts"])
def test_the_check_fails_once_a_loader_does_not_count_or_needs_no_passed_test(
    monkeypatch: pytest.MonkeyPatch, counts: bool
) -> None:
    check = fresh_proof.CHECKS["fixture-closes-on-loading-tests"]
    assert check is fixture_loaders_count.counted
    assert check() is True
    monkeypatch.setattr(tests_only_proof, "_loader_passed", lambda *_: counts)
    assert check() is False
