import re
import threading
from collections.abc import Iterator
from time import thread_time

import pytest

from scripts.events import request_counts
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
    line, _ = capsys.readouterr().err.splitlines()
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
    line, _ = capsys.readouterr().err.splitlines()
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


@pytest.mark.feature("hub-names-busy-loop")
def test_threads_of_one_name_are_added_up_and_none_falls_under_ended(
    released: threading.Event, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    cost, done = thread_cost.ThreadCost(), threading.Event()
    threading.Thread(target=_burn, args=(done, released), name="bus", daemon=True).start()
    threading.Thread(target=released.wait, args=(30,), name="bus", daemon=True).start()
    assert done.wait(30)
    monkeypatch.setattr(thread_cost, "REPORT_S", 0.0)
    cost.report({})
    shares = _shares(capsys.readouterr().err.splitlines()[0])
    assert shares["bus"] > shares.get("ended", 0.0)


@pytest.mark.feature("hub-names-busy-loop")
def test_the_report_counts_the_bus_calls_of_each_loop_since_the_last_one(
    released: threading.Event, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    asked = threading.Semaphore(0)

    def ask(times: int, held: threading.Event) -> None:
        for _ in range(times):
            request_counts.called()
        asked.release()
        held.wait(30)

    gone = threading.Event()
    gone.set()
    request_counts.called()
    cost = thread_cost.ThreadCost()
    loops = {
        name: threading.Thread(target=ask, args=(times, released), daemon=True)
        for name, times in (("timers", 3), ("readiness", 5), ("pulls", 0))
    }
    ended = threading.Thread(target=ask, args=(2, gone), daemon=True)
    ended.start()
    ended.join(30)
    assert asked.acquire(timeout=30)
    for loop in loops.values():
        loop.start()
    assert all(asked.acquire(timeout=30) for _ in loops)
    monkeypatch.setattr(thread_cost, "REPORT_S", 0.0)
    cost.report(loops)
    cost.report(loops)
    lines = [line for line in capsys.readouterr().err.splitlines() if line.startswith("hub: bus calls")]
    counted = dict(re.findall(r"([\w-]+)=(\d+)", lines[0]))
    assert int(counted["readiness"]) + int(counted["timers"]) + int(counted.get("ended", 0)) == 10
    assert int(counted["readiness"]) >= 5 and int(counted["timers"]) >= 3 and "pulls" not in counted
    assert lines[1].endswith("s: none")
