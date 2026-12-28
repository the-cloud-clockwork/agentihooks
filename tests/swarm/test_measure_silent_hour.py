import time

import pytest

from scripts.swarm.health import night_watch
from scripts.swarm.tick import MASTER_DOWN
from scripts.swarm_v2 import stand_in
from tests.swarm.test_master_critical import MINUTE, Watched
from tests.swarm.test_master_critical import watched as watched
from tests.swarm.test_stand_in_holds_launches import SILENT_MINUTES, acting, hive, second_master
from tests.swarm.test_tick import FakeRuntime, store  # noqa: F401

pytestmark = pytest.mark.unit


@pytest.mark.parametrize(
    "plant", ["none", "no-record", "no-hold", "not-seated", "watch-only", "late-hold", "late-seat"]
)
@pytest.mark.parametrize("kind", ["old", "new"])
def test_plant(watched: Watched, monkeypatch: pytest.MonkeyPatch, kind: str, plant: str) -> None:
    swarm, runtime = watched.store, FakeRuntime()
    watched.herdr = runtime
    second_master(swarm, runtime)
    hive(swarm, "root", 1)
    if plant != "no-record":
        acting(swarm, 1)
    if plant == "watch-only":
        monkeypatch.setattr(night_watch, "_seat_held", lambda watch: False)
    began, first = time.perf_counter(), dict[str, int]()
    for minute in range(10, 71) if kind == "old" else SILENT_MINUTES:
        if plant == "no-hold" or (plant == "late-hold" and minute >= 52):
            monkeypatch.setattr(stand_in, "refusal", lambda *args, **kwargs: "")
            monkeypatch.setattr(stand_in, "front_home", lambda *args: None)
        if plant == "not-seated" or (plant == "late-seat" and minute >= 57):
            monkeypatch.setattr(stand_in, "seated", lambda *args: "")
        hive(swarm, "spare", 1_000 + minute * MINUTE)
        watched.passes([minute])
        alerts = [text for source, text in getattr(watched.ledger, "alerts", []) if source == night_watch.SEAT]
        down = [note for note in watched.ledger.notes if note.startswith(MASTER_DOWN)]
        seen = {
            "launch": runtime.masters,
            "forced": watched.forced,
            "started": watched.started,
            "raised": watched.seats.raised,
            "alert": alerts,
            "down": down,
        }
        for name, found in seen.items():
            if found:
                first.setdefault(name, minute)
    pytest.fail(f"MEASURE {plant} {kind} {time.perf_counter() - began:.2f}s first seen {first}")
