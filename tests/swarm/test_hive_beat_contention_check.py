from collections.abc import Callable

import pytest

from scripts.feature_checks.registered import hive_beat_contention
from scripts.hive import daemon_failures
from scripts.inbox.receipts import DispatchError, InboxContention
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit
CHECK = "hive-beat-contention"


@pytest.mark.feature("hive-daemon-survives-contention")
def test_the_hive_beat_contention_check_passes_on_the_shipped_step() -> None:
    assert fresh_proof.CHECKS[CHECK] is hive_beat_contention.check
    assert fresh_proof.CHECKS[CHECK]() is True


@pytest.mark.feature("hive-daemon-survives-contention")
@pytest.mark.parametrize(
    ("attribute", "replacement"),
    [("lost", lambda: (InboxContention,)), ("StateConflict", DispatchError)],
    ids=["lost", "wider"],
)
def test_the_hive_beat_contention_check_refuses_a_reconnect_or_a_wider_catch(
    monkeypatch: pytest.MonkeyPatch, attribute: str, replacement: object
) -> None:
    monkeypatch.setattr(daemon_failures, attribute, replacement)
    assert fresh_proof.CHECKS[CHECK]() is False


@pytest.mark.feature("hive-daemon-survives-contention")
def test_the_hive_beat_contention_check_refuses_a_step_that_lets_the_contention_out(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def step(writes: daemon_failures.WriteFailures, name: str, action: Callable[[], None]) -> bool:
        raise InboxContention("probe")

    monkeypatch.setattr(daemon_failures.WriteFailures, "step", step)
    assert fresh_proof.CHECKS[CHECK]() is False
