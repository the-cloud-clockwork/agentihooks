import subprocess
from contextlib import contextmanager
from typing import Any
from unittest.mock import patch

import pytest
from nats.aio.client import Client
from nats.aio.subscription import Subscription

from scripts.events import nats_batch
from scripts.swarm import fresh_proof

CHECK = "drill-waits-for-late-answer"


@pytest.mark.feature("drill-late-answer-session-check")
def test_registered_check_uses_the_drill_client_without_containers_and_restores_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def refused(*args: object, **kwargs: object) -> None:
        raise AssertionError("the check must use a made up clock and server transport only")

    monkeypatch.setattr(subprocess, "run", refused)
    before = Client.request, Subscription.next_msg, nats_batch.TIMEOUT_S
    assert CHECK in fresh_proof.CHECKS
    assert fresh_proof.CHECKS[CHECK]() is True
    assert fresh_proof.CHECKS[CHECK]() is True
    assert (Client.request, Subscription.next_msg, nats_batch.TIMEOUT_S) == before


@pytest.mark.feature("drill-late-answer-session-check")
def test_check_refuses_the_client_before_the_patience_repair() -> None:
    from scripts.packaging import failover_patience as patience

    @contextmanager
    def before_repair() -> Any:
        yield patience.Answers()

    with patch.object(patience, "late_answers", before_repair):
        assert fresh_proof.CHECKS[CHECK]() is False


@pytest.mark.feature("drill-late-answer-session-check")
@pytest.mark.parametrize("seconds", [5.0, 20.0])
def test_check_refuses_a_shortened_or_widened_end(seconds: float) -> None:
    from scripts.packaging import failover_patience as patience

    with patch.object(patience, "ANSWER_S", seconds):
        assert fresh_proof.CHECKS[CHECK]() is False
