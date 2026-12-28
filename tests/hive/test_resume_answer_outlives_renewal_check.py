from typing import Any

import pytest

from scripts.feature_checks import resume_answer_outlives_renewal
from scripts.hive import orders
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit

CHECK = "resume-answer-outlives-renewal"


@pytest.mark.feature("hub-dead-resume")
def test_the_fresh_check_of_the_resume_answer_passes() -> None:
    assert fresh_proof.CHECKS[CHECK] is resume_answer_outlives_renewal.outlives
    assert fresh_proof.CHECKS[CHECK]() is True


def _raising(self: Any, _order: Any, receipt: str) -> None:
    self.orders.redis.expire(f"{receipt}:running", orders.RESUME_RUN_SECONDS)


@pytest.mark.parametrize(
    ("owner", "name", "broken"),
    [(orders.Consumer, "_renew_running", _raising), (orders, "answer", lambda *_: None)],
)
@pytest.mark.feature("hub-dead-resume")
def test_the_fresh_check_of_the_resume_answer_sees_a_renewal_that_ends_and_a_lost_answer(
    owner: Any, name: str, broken: object, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(resume_answer_outlives_renewal, "WAIT_S", 0.2)
    monkeypatch.setattr(owner, name, broken)
    assert fresh_proof.CHECKS[CHECK]() is False
