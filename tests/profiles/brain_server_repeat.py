"""Thirty bound launches on a loaded runner; run by path in a Proofs run beside the mutation baseline test."""

import json
import os
import subprocess
import sys
import urllib.request
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

from scripts import mcp_daemon
from tests.profiles import test_brain_server_once as once

world, doctrine_world, brain = once.world, once.doctrine_world, once.brain
folder, ports, serve = once.folder, once.ports, once.serve


@pytest.fixture(scope="module", autouse=True)
def load() -> Iterator[None]:
    burners = [subprocess.Popen([sys.executable, "-c", "while True: pass"]) for _ in range(2)]
    yield
    for burner in burners:
        burner.kill()
        burner.wait(timeout=15)


@pytest.mark.parametrize("attempt", range(30))
def test_repeated_bound_launch(
    brain: dict[str, Path], world: dict[str, Any], serve: once.Serve, monkeypatch: pytest.MonkeyPatch, attempt: int
) -> None:
    try:
        once.test_a_bound_launch_gives_up_its_entry_only_for_the_brain_it_is_bound_to(brain, world, serve, monkeypatch)
    except AssertionError as exc:
        place = f"http://127.0.0.1:{os.environ['MCP_PORT']}{mcp_daemon.STATE_PATH}"
        try:
            with urllib.request.urlopen(place, timeout=30) as reply:
                changed = json.load(reply)["changed"]
        except OSError as gone:
            changed = [f"no answer: {gone}"]
        pytest.fail(f"{exc}\nchanged: {len(changed)} {changed[:3]}\nload: {os.getloadavg()}", pytrace=False)
