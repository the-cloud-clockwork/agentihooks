import json
import multiprocessing
import os
import subprocess
import sys
import time
import urllib.request
from multiprocessing.synchronize import Event
from pathlib import Path

import pytest

from scripts.swarm import commands
from scripts.swarm.store import RedisStore, SwarmConfig
from tests.inbox.records_process import child_environ, served
from tests.swarm_ledger.test_remote_control_process import BOOT, ROOT, wait_ready

PROFILED = """
import cProfile, io, pstats, sys as _sys, time as _time
_put = Front.do_PUT
def do_PUT(self):
    before = set(_sys.modules)
    wall, cpu = _time.perf_counter(), _time.thread_time()
    profile = cProfile.Profile(_time.perf_counter)
    profile.enable()
    try:
        return _put(self)
    finally:
        profile.disable()
        spent = _time.perf_counter() - wall, _time.thread_time() - cpu, len(set(_sys.modules) - before)
        print('PUT wall %.2f cpu %.2f new modules %d' % spent)
        for order in ('tottime', 'cumulative'):
            out = io.StringIO()
            pstats.Stats(profile, stream=out).sort_stats(order).print_stats(45)
            print(out.getvalue(), flush=True)
Front.do_PUT = do_PUT
server.serve_forever()
"""


def burn(stop: Event) -> None:
    while not stop.is_set():
        sum(range(10000))


@pytest.mark.parametrize("load", [0, 3])
@pytest.mark.parametrize("bytecode", [True, False])
def test_measure(tmp_path: Path, load: int, bytecode: bool) -> None:
    boot = BOOT.replace("server.serve_forever()\n", PROFILED)
    cpus = len(os.sched_getaffinity(0))
    stop = multiprocessing.Event()
    burners = [multiprocessing.Process(target=burn, args=(stop,), daemon=True) for _ in range(load * cpus)]
    with served(tmp_path) as (client, url):
        saved = RedisStore(client)
        saved.create(SwarmConfig("sw", str(ROOT), 0, 0, state="running"))
        commands.bind(saved, "sw", "home")
        commands.publish(saved, "sw", {"tasks": {}, "agents": []}, {})
        ready, log = tmp_path / "ready.json", tmp_path / "server.log"
        env = {**os.environ, "PATH": "", "PYTHONPATH": str(ROOT), **child_environ(tmp_path / "home", url)}
        if not bytecode:
            env |= {"PYTHONDONTWRITEBYTECODE": "1", "PYTHONPYCACHEPREFIX": str(tmp_path / "none")}
        for burner in burners:
            burner.start()
        times: list[tuple[str, float]] = []
        with log.open("w") as out:
            began = time.monotonic()
            argv = [sys.executable, "-c", boot, str(ROOT), str(tmp_path / "ledger"), str(ready)]
            process = subprocess.Popen(argv, env=env, stdout=out, stderr=out)
            try:
                found = wait_ready(ready, process, began + 50)
                assert found, log.read_text()
                times.append(("ready", round(time.monotonic() - began, 2)))
                headers = {
                    "Host": found["host"],
                    "X-Ledger-Token": found["token"],
                    "Content-Type": "application/json",
                }
                for turn in range(3):
                    began = time.monotonic()
                    target = f"http://127.0.0.1:{found['port']}/api/swarm/sw"
                    request = urllib.request.Request(target, b'{"action": "pause"}', headers, method="PUT")
                    with urllib.request.urlopen(request, timeout=40) as reply:
                        json.load(reply)
                    times.append((f"put {turn}", round(time.monotonic() - began, 2)))
            finally:
                stop.set()
                process.terminate()
                process.wait(timeout=10)
        pytest.fail(f"MEASURE load={load} bytecode={bytecode} cpus={cpus} {times}\n{log.read_text()[:14000]}")
