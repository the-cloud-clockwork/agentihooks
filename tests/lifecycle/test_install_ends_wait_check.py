"""The fresh session check of the install wait answers no once an install delivers no receipt or matches wrongly."""

import pytest

from scripts.feature_checks import install_ends_wait
from scripts.swarm import fresh_proof, install_wait

pytestmark = pytest.mark.unit


@pytest.mark.feature("install-ends-task-wait")
def test_the_registered_check_passes_on_this_build() -> None:
    assert fresh_proof.CHECKS["install-ends-task-wait"] is install_ends_wait.ended
    assert install_ends_wait.ended() is True


@pytest.mark.feature("install-ends-task-wait")
def test_the_check_fails_once_the_install_delivers_no_receipt(monkeypatch: pytest.MonkeyPatch) -> None:
    def silent(*_args: object) -> None:
        return

    monkeypatch.setattr(install_wait, "publish", silent)
    assert install_ends_wait.ended() is False


@pytest.mark.feature("install-ends-task-wait")
@pytest.mark.parametrize("matched", [True, False])
def test_the_check_fails_once_every_commit_or_none_counts_as_installed(
    monkeypatch: pytest.MonkeyPatch, matched: bool
) -> None:
    def answer(*_args: object) -> bool:
        return matched

    monkeypatch.setattr(install_wait, "contains", answer)
    assert install_ends_wait.ended() is False
