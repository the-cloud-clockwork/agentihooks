import json
import os
import pty
import subprocess
import sys
from pathlib import Path

import pytest

from hooks.context import operator_words
from scripts.hive import master_google

pytestmark = pytest.mark.unit


@pytest.mark.feature("master-google-holder-terminal-silence")
def test_failed_renewals_leave_the_terminal_and_its_unsent_input_empty(tmp_path: Path) -> None:
    terminal, child = pty.openpty()
    script = """
from scripts import openbao_kv
from scripts.hive import master_google
def refuse(*args: object, **kwargs: object) -> None:
    raise openbao_kv.OpenBaoError(403, "must-never-reach-a-log")
holder = master_google.Holder()
holder._bao = openbao_kv.OpenBao("http://unused", "fixture", refuse)
holder.renew()
holder.renew()
"""
    try:
        result = subprocess.run(
            [sys.executable, "-c", script],
            env={**os.environ, "AGENTIHOOKS_HOME": str(tmp_path)},
            stdin=child,
            stdout=child,
            stderr=child,
            timeout=30,
            check=False,
        )
        os.set_blocking(terminal, False)
        try:
            printed = os.read(terminal, 65536).decode()
        except BlockingIOError:
            printed = ""
        assert result.returncode == 0
        assert (printed, operator_words.unsent(f"❯ {printed}", "rig")) == ("", False)
    finally:
        os.close(child)
        os.close(terminal)
    logs = list((tmp_path / "logs" / "master-google").glob("*.log"))
    assert len(logs) == 1
    lines = logs[0].read_text().splitlines()
    assert len(lines) == 2
    assert all(json.loads(line)["error"] == "OpenBaoError" for line in lines)
    assert all(json.loads(line)["status"] == 403 for line in lines)
    assert "must-never-reach-a-log" not in logs[0].read_text()


@pytest.mark.feature("master-google-holder-terminal-silence")
def test_a_failed_log_write_never_falls_back_to_the_terminal(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    from hooks import config
    from scripts import openbao_kv

    blocked = tmp_path / "file"
    blocked.touch()
    monkeypatch.setattr(config, "AGENTIHOOKS_HOME", str(blocked))

    def refuse(*args: object, **kwargs: object) -> None:
        raise openbao_kv.OpenBaoError(0, "must-never-reach-the-terminal")

    monkeypatch.setattr(openbao_kv, "renew_self", refuse)
    holder = master_google.Holder()
    holder._bao = openbao_kv.OpenBao("http://unused", "fixture")
    holder.renew()
    assert capfd.readouterr() == ("", "")
