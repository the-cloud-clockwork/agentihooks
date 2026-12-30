"""The live check of the lost dev round answers no once the watchdog leaves dev rounds out or starts a replaced one."""

from typing import Any

import pytest

from scripts import ci_lost_runner
from scripts.feature_checks import lost_dev_round
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit


@pytest.mark.feature("lost-dev-round-ends-soon")
def test_the_registered_check_sees_a_lost_dev_round_end_soon() -> None:
    assert fresh_proof.CHECKS["lost-dev-round-ends-soon"] is lost_dev_round.ends_soon
    assert lost_dev_round.ends_soon() is True


def _never(_repo: str, _run: dict[str, Any]) -> bool:
    return False


@pytest.mark.feature("lost-dev-round-ends-soon")
@pytest.mark.parametrize(("name", "broken"), [("WATCHED", {"test.yml": ""}), ("newer_round", _never)])
def test_the_registered_check_fails_once_dev_rounds_are_unwatched_or_replaced_ones_start_again(
    name: str, broken: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(ci_lost_runner, name, broken)
    assert lost_dev_round.ends_soon() is False
