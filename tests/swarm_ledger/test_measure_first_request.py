import json
import os
import subprocess
import sys
import time
import urllib.request
from pathlib import Path

import pytest

from scripts.swarm import commands
from scripts.swarm.store import RedisStore, SwarmConfig
from tests.inbox.records_process import child_environ, served
from tests.swarm_ledger.test_remote_control_process import BOOT, ROOT, wait_ready

TIMED = """
import cProfile, io, pstats, sys as _sys, time as _time
_put = Front.do_PUT
def do_PUT(self):
    before = set(_sys.modules)
    wall, cpu = _time.perf_counter(), _time.process_time()
    profile = cProfile.Profile(_time.perf_counter)
    if PROFILE:
        profile.enable()
    try:
        return _put(self)
    finally:
        profile.disable()
        new = len(set(_sys.modules) - before)
        spent = _time.perf_counter() - wall, _time.process_time() - cpu, new
        print('PUT wall %.2f process cpu %.2f new modules %d' % spent, flush=True)
        if PROFILE and new > 50:
            for order in ('tottime', 'cumulative'):
                out = io.StringIO()
                pstats.Stats(profile, stream=out).sort_stats(order).print_stats(40)
                print(out.getvalue(), flush=True)
Front.do_PUT = do_PUT
server.serve_forever()
"""
BURN = """
import time
end = time.monotonic() + 35
while time.monotonic() < end:
    pass
"""


@pytest.mark.xdist_group("measure-first-request")
@pytest.mark.parametrize(
    ("bytecode", "burners", "profile"), [(True, 0, False), (False, 0, False), (False, 3, False), (False, 0, True)]
)
def test_measure(tmp_path: Path, bytecode: bool, burners: int, profile: bool) -> None:
    boot = BOOT.replace("server.serve_forever()\n", f"PROFILE = {profile}\n{TIMED}")
    core = {min(os.sched_getaffinity(0))}
    times: list[tuple[str, float]] = []
    load: list[subprocess.Popen[bytes]] = []
    with served(tmp_path) as (client, url):
        saved = RedisStore(client)
        saved.create(SwarmConfig("sw", str(ROOT), 0, 0, state="running"))
        commands.bind(saved, "sw", "home")
        commands.publish(saved, "sw", {"tasks": {}, "agents": []}, {})
        ready, log = tmp_path / "ready.json", tmp_path / "server.log"
        env = {**os.environ, "PATH": "", "PYTHONPATH": str(ROOT), **child_environ(tmp_path / "home", url)}
        if not bytecode:
            env |= {"PYTHONDONTWRITEBYTECODE": "1", "PYTHONPYCACHEPREFIX": str(tmp_path / "none")}
        with log.open("w") as out:
            began = time.monotonic()
            argv = [sys.executable, "-c", boot, str(ROOT), str(tmp_path / "ledger"), str(ready)]
            process = subprocess.Popen(argv, env=env, stdout=out, stderr=out)
            try:
                for _ in range(burners):
                    load.append(subprocess.Popen([sys.executable, "-c", BURN]))
                    os.sched_setaffinity(load[-1].pid, core)
                if burners:
                    os.sched_setaffinity(process.pid, core)
                found = wait_ready(ready, process, began + 25)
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
                    with urllib.request.urlopen(request, timeout=20) as reply:
                        json.load(reply)
                    times.append((f"put {turn}", round(time.monotonic() - began, 2)))
            except (OSError, TypeError) as error:
                times.append((f"{type(error).__name__}: {error}", round(time.monotonic() - began, 2)))
            finally:
                for running in [*load, process]:
                    running.kill()
                    running.wait(timeout=10)
    case = f"bytecode={bytecode} burners={burners} profile={profile} load={os.getloadavg()}"
    pytest.fail(f"MEASURE {case} {times}\n{log.read_text()[:16000]}")
