from types import SimpleNamespace
from typing import Any

import pytest

from scripts.inbox.old_volume import OldKeys
from scripts.storage import errors
from scripts.swarm import gate_wait, redis_grace
from scripts.swarm.store import Unreachable

pytestmark = pytest.mark.unit

HELD = "the swarm's keys are not open in NATS records, whose gate says held"
SILENT = "the records did not answer in 5s"


def _clock(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    now, slept = [0.0], list[float]()

    def sleep(seconds: float) -> None:
        slept.append(seconds)
        now[0] += seconds

    monkeypatch.setattr(gate_wait, "time", SimpleNamespace(monotonic=lambda: now[0], sleep=sleep))
    return slept


def _opens(refusals: list[BaseException]) -> Any:
    left = list(refusals)

    def opens() -> str:
        if left:
            raise left.pop(0)
        return "store"

    return opens


def _unreachable(cause: BaseException) -> Unreachable:
    wrapped = Unreachable(f"Redis is unreachable ({cause})")
    wrapped.__cause__ = cause
    return wrapped


@pytest.mark.feature("starters-wait-for-the-record-gate")
def test_a_starter_waits_through_silent_and_held_records_and_goes_on_with_the_open_gate(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    slept = _clock(monkeypatch)
    refusals = [errors.StoreSilent(SILENT), errors.StoreGone(HELD), _unreachable(errors.StoreGone(HELD))]
    assert gate_wait.reached(_opens(refusals), "hub") == "store"
    assert slept == [1.0, 2.0, 4.0]
    said = capsys.readouterr().err.splitlines()
    assert [line.startswith("hub: ") for line in said] == [True] * 4
    assert (SILENT in said[0], HELD in said[1], HELD in said[2]) == (True, True, True)
    assert said[3] == "hub: the swarm's records answer with an open gate after 7s"


@pytest.mark.feature("starters-wait-for-the-record-gate")
def test_a_starter_outwaits_the_grace_window_at_a_pause_that_stays_short(monkeypatch: pytest.MonkeyPatch) -> None:
    slept = _clock(monkeypatch)
    assert gate_wait.reached(_opens([errors.StoreGone(HELD)] * 400), "hive serve") == "store"
    assert len(slept) == 400
    assert max(slept) == gate_wait.PAUSE_CAP_S == 5.0
    assert sum(slept) > 10 * redis_grace.DEFAULT_GRACE_S


def test_a_start_that_never_waited_says_nothing(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    slept = _clock(monkeypatch)
    assert gate_wait.reached(_opens([]), "hub") == "store"
    assert (slept, capsys.readouterr().err) == ([], "")


def test_the_wait_takes_the_sleep_of_its_caller(monkeypatch: pytest.MonkeyPatch) -> None:
    slept, own = _clock(monkeypatch), list[float]()
    assert gate_wait.reached(_opens([errors.StoreSilent(SILENT)] * 2), "controller", own.append) == "store"
    assert (slept, own) == ([], [1.0, 2.0])


@pytest.mark.feature("starters-wait-for-the-record-gate")
@pytest.mark.parametrize(
    "refusal",
    [
        errors.LoginRefused("the login was refused"),
        OldKeys("the store is empty beside its old volume"),
        errors.NoSettings("this process has no NATS settings"),
        errors.NotPermitted("the login may not read the gate"),
        _unreachable(errors.LoginRefused("the login was refused")),
        Unreachable("swarm fixture is not configured"),
        ValueError("a fault of the code"),
    ],
)
def test_what_waiting_cannot_change_ends_the_start_at_once(
    monkeypatch: pytest.MonkeyPatch, refusal: BaseException
) -> None:
    slept = _clock(monkeypatch)
    with pytest.raises(type(refusal)) as raised:
        gate_wait.reached(_opens([refusal]), "hub")
    assert (raised.value, slept) == (refusal, [])
