from types import SimpleNamespace
from typing import Any

import pytest

from scripts.hub import runner
from scripts.storage import errors
from scripts.swarm import gate_wait, redis_grace

pytestmark = pytest.mark.unit

HELD = "the swarm's keys are not open in NATS records, whose gate says held"


def _hub(monkeypatch: pytest.MonkeyPatch, refusal: BaseException, refusals: int) -> tuple[list[str], list[float]]:
    asked, slept = list[str](), list[float]()

    def issued(holder: str) -> None:
        asked.append(holder)
        if len(asked) <= refusals:
            raise refusal

    def opened(config: Any) -> Any:
        raise OSError("the start went on")

    monkeypatch.setattr(runner, "_issued_credential", issued)
    monkeypatch.setattr(runner, "open_bus", opened)
    monkeypatch.setattr(gate_wait, "time", SimpleNamespace(monotonic=lambda: 0.0, sleep=slept.append))
    monkeypatch.setenv("AGENTIHOOKS_BUS", "nats")
    monkeypatch.setenv("AGENTIHOOKS_BUS_URL", "nats://127.0.0.1:4222")
    return asked, slept


@pytest.mark.feature("starters-wait-for-the-record-gate")
def test_the_hub_waits_at_its_start_for_as_long_as_the_records_stay_away(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    asked, slept = _hub(monkeypatch, errors.StoreGone(HELD), 200)
    with pytest.raises(OSError, match="the start went on"):
        runner.main(["run", "--once"])
    assert len(asked) == 201
    assert max(slept) == gate_wait.PAUSE_CAP_S
    assert sum(slept) > 5 * redis_grace.DEFAULT_GRACE_S
    assert capsys.readouterr().err.splitlines()[0].startswith("hub: ")


def test_the_hub_ends_its_start_at_once_on_a_refused_login(monkeypatch: pytest.MonkeyPatch) -> None:
    asked, slept = _hub(monkeypatch, errors.LoginRefused("the login was refused"), 1)
    with pytest.raises(errors.LoginRefused):
        runner.main(["run", "--once"])
    assert (len(asked), slept) == (1, [])
