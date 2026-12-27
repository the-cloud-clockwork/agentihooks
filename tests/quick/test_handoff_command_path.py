import shlex
import subprocess
import sys
from pathlib import Path

import pytest

from hooks.lifecycle import handoff_close
from scripts.quick import member, registry

pytestmark = [pytest.mark.unit, pytest.mark.feature("quick-swarm")]


@pytest.mark.parametrize("seat_name", ["master", "eng-1"])
@pytest.mark.parametrize("competing_install", [False, True])
def test_a_successor_uses_its_hook_install_when_the_shell_lost_its_path(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, seat_name: str, competing_install: bool
) -> None:
    install = tmp_path / "hook install" / "bin"
    install.mkdir(parents=True)
    interpreter = install / "python"
    interpreter.symlink_to(sys.executable)
    observed = tmp_path / "successor arguments"
    command = install / "agentihooks"
    command.write_text(f"#!/bin/sh\nprintf '%s\\n' \"$@\" > {shlex.quote(str(observed))}\n")
    command.chmod(0o755)
    other = tmp_path / "other install"
    other.mkdir()
    if competing_install:
        wrong_command = other / "agentihooks"
        wrong_command.write_text("#!/bin/sh\nexit 47\n")
        wrong_command.chmod(0o755)
    monkeypatch.setattr(sys, "executable", str(interpreter))
    monkeypatch.setenv("PATH", str(other))
    folder = tmp_path / "quick folder"
    seat = registry.Seat(1, seat_name, "w1:p2", "claude", f"quick-abc-{seat_name}")
    found = member.Member(folder, registry.Swarm("quick-abc", "/work", (seat,)), seat)

    argv = handoff_close.relaunch_command(found)
    result = subprocess.run(
        ["/bin/sh", "-c", shlex.join(argv)], env={"PATH": str(other)}, capture_output=True, text=True, check=False
    )

    assert result.returncode == 0, result.stderr
    expected = ["quick", "relaunch", seat_name, "--folder", str(folder), "--keep-trying"]
    assert observed.read_text().splitlines() == expected
    assert argv == [str(command), *expected]
