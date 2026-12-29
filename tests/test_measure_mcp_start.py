"""Measures the first start of the tool server from a fresh install. A proof branch only; never landed."""

import subprocess
import sys
from collections.abc import Iterator

import pytest

from tests.test_cli_upgrade import Machine, machine  # noqa: F401

START = """
import time
from scripts import mcp_daemon, tool_deps

mcp_daemon.PORT_WAIT_SECONDS = 150
begun = time.monotonic()
state = mcp_daemon.ensure_running("http", str(tool_deps.command_python()), str(mcp_daemon.ROOT))
print(f"{time.monotonic() - begun:.2f} running={state.running} {state.detail}")
"""


@pytest.fixture
def spinners(request: pytest.FixtureRequest) -> Iterator[int]:
    busy = [subprocess.Popen([sys.executable, "-c", "while True: pass"]) for _ in range(request.param)]
    yield request.param
    for one in busy:
        one.kill()
        one.wait()


@pytest.mark.network
@pytest.mark.timeout(900)
@pytest.mark.flaky(reruns=0)
@pytest.mark.parametrize("sample", [1, 2, 3])
@pytest.mark.parametrize("spinners", [0, 4, 12], indirect=True)
def test_first_start(machine: Machine, spinners: int, sample: int) -> None:  # noqa: F811
    first = machine.run(machine.python, "-c", START).stdout.strip()
    second = machine.run(machine.python, "-c", START).stdout.strip()
    pytest.fail(f"MEASURED spinners={spinners} first={first} | second={second}")
