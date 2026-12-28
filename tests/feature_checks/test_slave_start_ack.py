from typing import Any
from unittest.mock import patch

import pytest

from scripts.feature_checks import slave_start_ack
from scripts.hive import launch
from scripts.swarm import fresh_proof, seat_spawn

pytestmark = pytest.mark.unit


def _refuses(*_given: Any) -> bool:
    return False


def _keeps(*_given: Any) -> bool:
    return True


@pytest.mark.feature("slave-start-ack-own-beat")
def test_the_registered_check_holds() -> None:
    assert fresh_proof.CHECKS["slave-start-ack-own-beat"] is slave_start_ack.holds
    assert slave_start_ack.holds()
    assert slave_start_ack.probe()


@pytest.mark.feature("slave-start-ack-own-beat")
@pytest.mark.parametrize("answer", [_refuses, _keeps])
def test_the_check_fails_when_the_answer_is_judged_wrong(answer: Any) -> None:
    with patch.object(launch, "_unbound", answer):
        assert not slave_start_ack.probe()


@pytest.mark.feature("slave-start-ack-own-beat")
@pytest.mark.parametrize("answer", [_refuses, _keeps])
def test_the_check_fails_when_the_end_of_the_start_is_judged_wrong(answer: Any) -> None:
    with patch.object(seat_spawn, "may_live", answer):
        assert not slave_start_ack.probe()
