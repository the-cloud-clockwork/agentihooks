import subprocess
import threading
import time
from collections import Counter
from pathlib import Path
from typing import Any

import pytest

from scripts.swarm import promotion_owner
from scripts.tick import engine
from tests.swarm.test_master_critical import MINUTE, Watched
from tests.swarm.test_master_critical import watched as watched
from tests.swarm.test_stand_in_holds_launches import acting, hive, second_master
from tests.swarm.test_tick import FakeRuntime, store  # noqa: F401

pytestmark = pytest.mark.unit


@pytest.mark.parametrize("cheap", [False, True])
def test_measure(watched: Watched, monkeypatch: pytest.MonkeyPatch, cheap: bool) -> None:
    steps: Counter[str] = Counter()
    spawns: Counter[str] = Counter()
    spawned: Counter[str] = Counter()
    run_step, popen, start = engine.run_step, subprocess.Popen.__init__, threading.Thread.start
    threads: Counter[str] = Counter()

    def timed(step: Any, ctx: Any) -> Any:
        began = time.perf_counter()
        try:
            return run_step(step, ctx)
        finally:
            steps[step.name] += int((time.perf_counter() - began) * 1e6)

    def opened(self: Any, args: Any, *rest: Any, **kwargs: Any) -> None:
        name = " ".join(map(str, args))[:70] if isinstance(args, list) else str(args)[:70]
        began = time.perf_counter()
        popen(self, args, *rest, **kwargs)
        spawns[name] += 1
        spawned[name] += int((time.perf_counter() - began) * 1e6)

    def begun(self: Any) -> None:
        threads["all"] += 1
        start(self)

    monkeypatch.setattr(engine, "run_step", timed)
    monkeypatch.setattr(subprocess.Popen, "__init__", opened)
    monkeypatch.setattr(threading.Thread, "start", begun)
    if cheap:
        monkeypatch.setattr(promotion_owner, "repository", lambda repo: str(Path(repo).resolve()))
    swarm, runtime = watched.store, FakeRuntime()
    watched.herdr = runtime
    second_master(swarm, runtime)
    hive(swarm, "root", 1)
    acting(swarm, 1)
    began, cpu = time.perf_counter(), time.process_time()
    slow: list[int] = []
    for minute in range(10, 71):
        hive(swarm, "spare", 1_000 + minute * MINUTE)
        at = time.perf_counter()
        watched.passes([minute])
        slow.append(int((time.perf_counter() - at) * 1000))
    lines = [f"MEASURE cheap={cheap} wall={time.perf_counter() - began:.2f} cpu={time.process_time() - cpu:.2f}"]
    lines += [f"MEASURE passes ms {slow}", f"MEASURE threads {threads['all']} steps {len(steps)}"]
    lines += [f"MEASURE step {name} {us / 1000:.0f} ms" for name, us in steps.most_common(25)]
    lines += [f"MEASURE spawn {n} times {spawned[name] / 1000:.0f} ms {name}" for name, n in spawns.most_common(15)]
    pytest.fail("\n".join(lines))
