"""Live check that every numbered Claude master starts and resumes with Remote Control under its own seat number and a
slave without it. The launch is read where the swarm hands it over, in a process of its own, and starts nothing."""

import subprocess
import sys
from collections.abc import Callable
from contextlib import suppress
from functools import partial
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import Mock, patch

SECONDS, SLUG, WITHOUT = 60, "probe", "launched without"
SEATS = {f"master@{SLUG}": 1, f"master-2@{SLUG}": 2, f"master-3@{SLUG}": 3}
LAUNCH = {"harness": "claude", "profile": "master", "model": "opus", "effort": "high", "account": "probe"}


class _Handed(Exception):
    pass


def _title(start: Callable[[], object]) -> str:
    """The Remote Control title in the launch ``start`` hands over, or that it has none; empty when nothing launched."""
    from scripts.swarm import remote_control
    from scripts.swarm.runtime import HerdrRuntime

    passed: list[str] = []

    def handed(*args: Any, **_: Any) -> None:
        argv: list[str] = args[-1]
        passed.extend(argv[argv.index("--") + 1 :])
        raise _Handed

    with patch.object(HerdrRuntime, "_launch", handed), suppress(_Handed):
        start()
    if remote_control.FLAG in passed:
        return passed[passed.index(remote_control.FLAG) + 1]
    return WITHOUT if passed else ""


def _titles(home: Path, lane: str, seat: str) -> tuple[str, str]:
    """The title one seat carries at its spawn and at its resume."""
    from scripts.swarm.runtime import HerdrRuntime
    from scripts.swarm.store import AgentRecord, SwarmConfig

    runtime = HerdrRuntime(home=home, run=Mock(), choose=Mock(return_value=("claude", "open")), herdr=Mock())
    config, name = SwarmConfig(SLUG, str(home), 1, 1), f"{lane}@abcdef-0001"
    launch = LAUNCH if lane == "slave" else None
    task: dict[str, Any] = {"id": lane, "title": SLUG, "seat": seat, "launch_assignment": launch}
    agent = AgentRecord(
        name, lane, lane, harness="claude", profile="master", seat=seat, account="probe", conversation_id="probe"
    )
    spawned = _title(partial(runtime.spawn, config, lane, name, task))
    return spawned, _title(partial(runtime.resume, config, agent, "resume"))


def probe() -> bool:
    """Whether masters 1, 2 and 3 carry their own title at spawn and resume and a slave on their login carries none."""
    from scripts.swarm import slave_login

    with TemporaryDirectory() as folder, patch.object(slave_login, "slot", return_value=1):
        home = Path(folder)
        masters = {number: _titles(home, "master", seat) for seat, number in SEATS.items()}
        slave = _titles(home, "slave", f"slave-2@{SLUG}")
    expected = {number: (f"master {number} · {SLUG}",) * 2 for number in SEATS.values()}
    return (masters, slave) == (expected, (WITHOUT, WITHOUT))


def numbered() -> bool:
    """The probe, run in its own process."""
    command = [sys.executable, "-m", "scripts.feature_checks.master_remote_control"]
    root = Path(__file__).resolve().parents[2]
    return subprocess.run(command, cwd=root, capture_output=True, timeout=SECONDS).returncode == 0


if __name__ == "__main__":
    sys.exit(0 if probe() else 1)
