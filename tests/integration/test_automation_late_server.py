import json
import os
import signal
import subprocess
import sys
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from scripts.packaging import automation_drill, failover_drill
from tests.events import nats_server

FIXTURES = Path(__file__).parent
NETWORK = "drill"
STALL_SECONDS = 11
HOST = """
import os, signal, socket, sys, threading

host, server, stall, seconds, action = sys.argv[1:]
sys.argv = ["automation", action]
socket.gethostname = lambda: host
from workstation_failover import automation

owner, name = {"beat": (automation.registry, "beat"), "successor": (automation, "occupy")}.get(stall, (None, ""))
call = getattr(owner, name) if owner else None
resume = threading.Timer(float(seconds), os.kill, (int(server), signal.SIGCONT))
resume.daemon = True


def freeze_server_once(*args, **more):
    if resume.ident is None:
        os.kill(int(server), signal.SIGSTOP)
        resume.start()
    return call(*args, **more)


if owner:
    setattr(owner, name, freeze_server_once)
automation.main()
"""

Answer = subprocess.CompletedProcess[str]


class Hosts:
    """Plays docker for the automation case: every host is a process of this machine, and all share one real server.
    The proof's own hive beats only once while it is proved, so no second beat hides how old the stall made the first."""

    def __init__(self, url: str, server: int, stall: str) -> None:
        self.server, self.stall = server, stall
        self.running: dict[str, subprocess.Popen[bytes]] = {}
        self.left: set[str] = set()
        self.slowest = 0.0
        self.environ = {
            **os.environ,
            "AGENTIHOOKS_BUS": "nats",
            "AGENTIHOOKS_BUS_URL": url,
            "AGENTIHOOKS_SWARM_STORE": "records",
            "AGENTIHOOKS_SWARM_STORE_CREATE": "1",
            "PYTHONPATH": os.pathsep.join([str(FIXTURES), str(FIXTURES.parents[1])]),
        }

    def run(self, args: tuple[str, ...]) -> Answer:
        host, action = args[args.index("--hostname") + 1], args[-1]
        stall = self.stall if action == "prove" else "none"
        command = [sys.executable, "-c", HOST, host, str(self.server), stall, str(STALL_SECONDS), action]
        if "-d" in args:
            quiet = subprocess.DEVNULL
            self.running[host] = subprocess.Popen(command, env=self.environ, stdout=quiet, stderr=quiet)
            return subprocess.CompletedProcess(args, 0, host, "")
        if action == "prove":
            self.running[host].send_signal(signal.SIGSTOP)
        done = subprocess.run(command, env=self.environ, text=True, capture_output=True, timeout=60)
        if action == "prove" and done.returncode == 0:
            self.slowest = json.loads(done.stdout)["slowest_answer"]
        return done

    def inspect(self, hosts: tuple[str, ...]) -> str:
        return json.dumps(
            [
                {
                    "Id": host,
                    "Mounts": [],
                    "State": {"Running": self.running[host].poll() is None},
                    "NetworkSettings": {"Networks": {} if host in self.left else {NETWORK: {}}},
                }
                for host in hosts
            ]
        )

    def docker(self, *args: str, check: bool = True) -> Answer:
        said = ""
        if args[0] == "run":
            return self.run(args)
        if args[0] in ("kill", "rm"):
            self.running[args[-1]].kill()
            self.running[args[-1]].wait()
        elif args[:2] == ("network", "disconnect"):
            self.left.add(args[-1])
        elif args[0] == "inspect":
            said = self.inspect(args[1:])
        elif args[0] == "ps":
            said = "nats\ncluster\n"
        else:
            raise AssertionError(f"the automation case asked docker for {args}")
        return subprocess.CompletedProcess(args, 0, said, "")


@pytest.fixture
def hosts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Callable[[str], Hosts]]:
    with nats_server.running(tmp_path / "store") as url:
        (ports,) = (tmp_path / "store-ports").glob("*.ports")
        server = int(ports.stem.rpartition("_")[2])

        def started(stall: str) -> Hosts:
            played = Hosts(url, server, stall)
            monkeypatch.setattr(failover_drill, "docker", played.docker)
            return played

        try:
            yield started
        finally:
            os.kill(server, signal.SIGCONT)


@pytest.mark.timeout(120)
@pytest.mark.feature("automation-only-failover")
@pytest.mark.parametrize("stall", ["beat", "successor"])
def test_the_automation_case_stays_green_when_its_server_freezes(
    hosts: Callable[[str], Hosts], tmp_path: Path, stall: str
) -> None:
    played = hosts(stall)
    automation_drill.run(NETWORK, "image", tmp_path)
    record = json.loads((tmp_path / "automation.json").read_text())
    assert record["grade"] == {"automation": "passed", "live_login": "unproven"}
    assert played.slowest >= STALL_SECONDS - 1
