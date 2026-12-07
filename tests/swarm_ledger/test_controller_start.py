import io
import os
import subprocess
import sys
from contextlib import redirect_stderr
from pathlib import Path
from typing import Any

import pytest

from scripts.swarm import ledger_watchdog
from scripts.swarm_ledger import server_compose


@pytest.mark.feature("adopted-controller-start-keeps-unattended-failures")
@pytest.mark.parametrize("flag", ["--ensure", "--reload"])
@pytest.mark.parametrize("failure", ["exit", "timeout"])
def test_watchdog_relaunch_keeps_auxiliary_failure_in_the_server_log(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, flag: str, failure: str
) -> None:
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    folder = tmp_path / "development-ledger"
    folder.mkdir()
    stack = tmp_path / ".agentihooks" / "swarm-stack"
    stack.mkdir(parents=True)
    (stack / ".env").write_text(f"SWARM_PORT=8765\nSWARM_ADOPT_LEDGER_DIR={folder}\n")
    logfile = folder / ".server.log"
    logfile.write_text("previous record\n")
    calls: list[list[str]] = []

    def compose(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(argv)
        if "controller" in argv and "up" in argv:
            if failure == "timeout":
                raise subprocess.TimeoutExpired(argv, server_compose.TIMEOUT_S)
            return subprocess.CompletedProcess(argv, 1, stdout="", stderr="auxiliary container start failed")
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    def ensure(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        assert argv == ["ledger", flag]
        assert kwargs["env"]["LEDGER_DIR"] == str(folder)
        stderr = io.StringIO()
        with redirect_stderr(stderr):
            error = server_compose.start(folder, {"HOME": str(tmp_path)}, compose)
        return subprocess.CompletedProcess(argv, int(bool(error)), stdout="", stderr=stderr.getvalue() or error)

    host = ledger_watchdog.Host(folder, tmp_path, lambda *_: None, ensure, lambda _: None, lambda: 0.0)
    assert ledger_watchdog.relaunch(host, ["ledger"], flag) == ""
    assert calls[-1][-5:] == ["up", "-d", "--no-deps", "api", "controller"]
    error = (
        f"docker compose timed out after {server_compose.TIMEOUT_S} seconds"
        if failure == "timeout"
        else "auxiliary container start failed"
    )
    lines = logfile.read_text().splitlines()
    assert lines[0] == "previous record"
    assert lines[1].endswith(f"Z api and controller were not brought up: {error}")
    assert len(lines) == 2


@pytest.mark.feature("adopted-controller-start-keeps-unattended-failures")
def test_a_warning_log_failure_does_not_fail_the_adopted_ledger_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(server_compose, "adopted", lambda folder, environ: True)
    (tmp_path / ".server.log").mkdir()

    def run(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        code = int("controller" in argv and "up" in argv)
        return subprocess.CompletedProcess(
            argv, code, stdout="", stderr="auxiliary container start failed" if code else ""
        )

    def ensure(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        error = server_compose.start(tmp_path, {"HOME": str(tmp_path)}, run)
        return subprocess.CompletedProcess(argv, int(bool(error)), stdout="", stderr=error)

    host = ledger_watchdog.Host(tmp_path, tmp_path, lambda *_: None, ensure, lambda _: None, lambda: 0.0)
    assert ledger_watchdog.relaunch(host, ["ledger"], "--ensure") == ""
    assert "auxiliary container start failed" in capsys.readouterr().err


@pytest.mark.feature("adopted-controller-start-keeps-unattended-failures")
def test_startup_warning_is_utf8_and_uses_utc_time_in_an_ascii_locale(tmp_path: Path) -> None:
    source = r"""
import subprocess
import sys
import time
from pathlib import Path
from unittest.mock import patch

from scripts.swarm_ledger import server_compose

folder = Path(sys.argv[1])
error = "cr\u00e9ation refus\u00e9e"

def run(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
    code = int("controller" in argv and "up" in argv)
    return subprocess.CompletedProcess(argv, code, stdout="", stderr=error if code else "")

utc = time.struct_time((2020, 1, 2, 3, 4, 5, 3, 2, 0))
with patch.object(server_compose, "adopted", return_value=True), patch.object(time, "gmtime", return_value=utc):
    assert server_compose.start(folder, {}, run) == ""
assert (folder / ".server.log").read_text(encoding="utf-8") == (
    f"2020-01-02T03:04:05Z api and controller were not brought up: {error}\n"
)
"""
    done = subprocess.run(
        [sys.executable, "-c", source, str(tmp_path)],
        env={**os.environ, "LC_ALL": "C", "PYTHONUTF8": "0", "PYTHONCOERCECLOCALE": "0"},
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )
    assert done.returncode == 0, done.stderr
