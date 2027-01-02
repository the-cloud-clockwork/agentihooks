"""The own clients of the hive launch and stability smokes outlive a message server that a full machine holds up."""

import ast
import os
import re
import signal
import subprocess
import sys
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest

from tests.events import nats_server

ROOT = Path(__file__).resolve().parents[2]
AGENT = ROOT / "tests/integration/hive_launch/agent.py"
STABILITY = ROOT / "scripts/packaging/stability-smoke.sh"
STEP = """
import importlib.util, os, signal, subprocess, sys, time
from pathlib import Path

spec = importlib.util.spec_from_file_location("agent", sys.argv[2])
agent = importlib.util.module_from_spec(spec)
spec.loader.exec_module(agent)
opened = agent.connect
server, seconds = int(sys.argv[3]), sys.argv[4]


def stopped():
    states = [path.read_text().rpartition(")")[2].split()[0] for path in Path(f"/proc/{server}/task").glob("*/stat")]
    return set(states) == {"T"}


def frozen():
    store = opened()
    store.redis.set(agent.READY, "ready")
    os.kill(server, signal.SIGSTOP)
    while not stopped():
        time.sleep(0.01)
    if seconds:
        subprocess.Popen(["sh", "-c", f"sleep {seconds}; kill -CONT {server}"])
    return store


agent.connect = frozen
agent.main()
"""
STORE_CALLS = {"connect", "redis_client", "run"}

Step = Callable[[str], subprocess.CompletedProcess[str]]


@pytest.fixture
def step(tmp_path: Path) -> Iterator[Step]:
    """One client of the hive launch smoke whose message server freezes once it is connected, for the seconds given or,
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
            "PYTHONPATH": str(ROOT),
        }

        def run(seconds: str) -> subprocess.CompletedProcess[str]:
            command = [sys.executable, "-c", STEP, "ready", str(AGENT), str(server), seconds]
            return subprocess.run(command, env=environ, text=True, capture_output=True, timeout=50)

        try:
            yield run
        finally:
            os.kill(server, signal.SIGCONT)


@pytest.mark.timeout(90)
@pytest.mark.feature("smoke-clients-wait-for-late-answer")
def test_the_launch_smoke_waits_for_a_server_that_answers_late(step: Step) -> None:
    done = step("7")
    assert done.returncode == 0, done.stderr


@pytest.mark.timeout(90)
@pytest.mark.feature("smoke-clients-wait-for-late-answer")
def test_the_launch_smoke_fails_at_a_fixed_end_when_the_server_is_gone(step: Step) -> None:
    done = step("")
    assert done.returncode == 1
    assert "StoreSilent: nats did not answer" in done.stderr
    assert done.stderr.splitlines()[-1] == "slowest answer 15.0s"


def programs() -> list[ast.Module]:
    """Every Python program the stability smoke runs inside its containers."""
    heredoc = re.compile(r"<<'PY'[^\n]*\n(.*?)\nPY\n", re.DOTALL)
    script = STABILITY.read_text()
    quoted = re.findall(r"python -c (?:\"\$0\"' \\\n *)?'([^']*)'", heredoc.sub("\n", script))
    return [ast.parse(program) for program in [*heredoc.findall(script), *quoted]]


def store_calls(tree: ast.AST) -> set[int]:
    return {
        id(node)
        for node in ast.walk(tree)
        if isinstance(node, ast.Call) and getattr(node.func, "id", getattr(node.func, "attr", "")) in STORE_CALLS
    }


@pytest.mark.feature("smoke-clients-wait-for-late-answer")
def test_every_store_client_of_the_stability_smoke_waits_for_a_late_answer() -> None:
    clients = [tree for tree in programs() if store_calls(tree)]
    assert len(clients) == 6
    for tree in clients:
        waits = [
            node
            for node in ast.walk(tree)
            if isinstance(node, ast.With) and ast.unparse(node.items[0].context_expr) == "late_answers()"
        ]
        covered = {call for wait in waits for call in store_calls(wait)}
        assert covered == store_calls(tree), ast.unparse(tree)
