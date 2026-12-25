import re
import threading
from collections.abc import Iterator
from time import thread_time

import pytest

from scripts.events.config import BusConfig
from scripts.events.envelope import Envelope
from scripts.events.factory import open_bus
from scripts.hub import registry, runner, thread_cost

pytestmark = pytest.mark.unit

BURNT_S = 0.3


@pytest.fixture
def released() -> Iterator[threading.Event]:
    held = threading.Event()
    yield held
    held.set()


def _burn(done: threading.Event, released: threading.Event) -> None:
    began = thread_time()
    while thread_time() - began < BURNT_S:
        sum(range(1000))
    done.set()
    released.wait(30)


def _shares(line: str) -> dict[str, float]:
    return {name: float(share) for name, share in re.findall(r"([^\s,=]+)=(\d+\.\d+)", line)}


@pytest.mark.feature("hub-names-busy-loop")
def test_the_report_names_the_loop_that_used_the_processor_and_not_the_one_at_rest(
    released: threading.Event, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    cost, done = thread_cost.ThreadCost(), threading.Event()
    busy = threading.Thread(target=_burn, args=(done, released), daemon=True)
    idle = threading.Thread(target=released.wait, args=(30,), daemon=True)
    busy.start()
    idle.start()
    assert done.wait(30)
    monkeypatch.setattr(thread_cost, "REPORT_S", 0.0)
    cost.report({"readiness": busy, "timers": idle})
    [line] = capsys.readouterr().err.splitlines()
    assert line.startswith("hub: processor ")
    assert _shares(line)["readiness"] > 0
    assert "timers" not in _shares(line)


@pytest.mark.feature("hub-names-busy-loop")
def test_the_report_counts_what_an_ended_thread_used(
    released: threading.Event, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    cost, done = thread_cost.ThreadCost(), threading.Event()
    released.set()
    ended = threading.Thread(target=_burn, args=(done, released), daemon=True)
    ended.start()
    ended.join(30)
    monkeypatch.setattr(thread_cost, "REPORT_S", 0.0)
    cost.report({})
    [line] = capsys.readouterr().err.splitlines()
    assert _shares(line)["ended"] > 0


@pytest.mark.feature("hub-names-busy-loop")
def test_a_hub_reports_its_detached_loop_by_name_once_the_minute_passed(
    released: threading.Event, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    done = threading.Event()

    def work(guard: object) -> None:
        _burn(done, released)

    def ignore(event: Envelope) -> None:
        pass

    busy = registry.Reactor("busy-loop", "swarm.*.busy.requested", ignore, poll=work)
    hosted = runner.HubRunner(open_bus(BusConfig(backend="memory")), registry.Registry(detached=[busy]), "a")
    hosted.run_once(timeout_ms=1)
    assert "hub: processor" not in capsys.readouterr().err
    assert done.wait(30)
    monkeypatch.setattr(thread_cost, "REPORT_S", 0.0)
    hosted.run_once(timeout_ms=1)
    released.set()
    hosted.stop()
    [line] = [line for line in capsys.readouterr().err.splitlines() if line.startswith("hub: processor")]
    assert _shares(line)["busy-loop"] > 0
