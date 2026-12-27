"""The live check of the deselect step answers no once a test is missed or a list of another run comes back."""

import pytest

from scripts import dep_manifest
from scripts.feature_checks import reuse_only_from_dev
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("deselect-reads-only-the-dev-plan")
def test_the_registered_check_sees_only_the_tests_dev_passed_left_out() -> None:
    assert fresh_proof.CHECKS["reuse-only-from-dev"] is reuse_only_from_dev.dev_alone
    assert reuse_only_from_dev.dev_alone()


@pytest.mark.feature("deselect-reads-only-the-dev-plan")
@pytest.mark.parametrize(
    "chosen",
    [
        {"tests": [], "files": []},
        {"tests": [reuse_only_from_dev.PASSED], "files": [], "branch": [reuse_only_from_dev.PASSED]},
    ],
)
def test_the_registered_check_fails_on_a_missed_test_or_a_list_of_another_run(
    monkeypatch: pytest.MonkeyPatch, chosen: dict[str, list[str]]
) -> None:
    monkeypatch.setattr(dep_manifest, "deselect", lambda *_: chosen)
    assert not reuse_only_from_dev.dev_alone()
