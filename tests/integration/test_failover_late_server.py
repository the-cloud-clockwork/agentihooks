import json
import os
import signal
import subprocess
import sys
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from tests.events import nats_server

FIXTURES = Path(__file__).parent
STEP = """
import os, signal, subprocess, sys
from workstation_failover import host

opened = host.context
server, seconds = int(sys.argv[2]), sys.argv[3]


def frozen():
    found = opened()
    os.kill(server, signal.SIGSTOP)
    if seconds:
        subprocess.Popen(["sh", "-c", f"sleep {seconds}; kill -CONT {server}"])
    return found


host.context = frozen
host.main()
"""

Step = Callable[[str], subprocess.CompletedProcess[str]]


@pytest.fixture
def step(tmp_path: Path) -> Iterator[Step]:
    """One host step of the drill whose message server freezes once the host is connected, for the seconds given or,
    with none, for good."""
    with nats_server.running(tmp_path / "store") as url:
        (ports,) = (tmp_path / "store-ports").glob("*.ports")
        server = int(ports.stem.rpartition("_")[2])
        environ = {
            **os.environ,
            "AGENTIHOOKS_BUS": "nats",
            "AGENTIHOOKS_BUS_URL": url,
            "AGENTIHOOKS_SWARM_STORE": "records",
            "AGENTIHOOKS_SWARM_STORE_CREATE": "1",
            "PYTHONPATH": os.pathsep.join([str(FIXTURES), str(FIXTURES.parents[1])]),
        }

        def run(seconds: str) -> subprocess.CompletedProcess[str]:
            command = [sys.executable, "-c", STEP, "ready", str(server), seconds]
            return subprocess.run(command, env=environ, text=True, capture_output=True, timeout=50)

        try:
            yield run
        finally:
            os.kill(server, signal.SIGCONT)


@pytest.mark.timeout(90)
@pytest.mark.feature("workstation-failover-independent-drill")
def test_a_host_step_waits_for_a_server_that_answers_late_and_names_its_slowest_answer(step: Step) -> None:
    done = step("7")
    assert done.returncode == 0, done.stderr
    answer = json.loads(done.stdout)
    assert answer["holder"] is None
    assert 6 <= answer["slowest_answer"] < 15


@pytest.mark.timeout(90)
@pytest.mark.feature("workstation-failover-independent-drill")
def test_a_host_step_fails_at_a_fixed_end_when_the_server_is_gone(step: Step) -> None:
    done = step("")
    assert done.returncode == 1
    assert "StoreSilent: nats did not answer" in done.stderr
    assert done.stderr.splitlines()[-1] == "slowest answer 15.0s"
    assert done.stdout == ""
