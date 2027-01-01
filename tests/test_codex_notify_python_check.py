"""The fresh session check of the Codex end of turn notice answers no once an install keeps a dead Python or takes his
notice."""

from pathlib import Path
from typing import Any

import pytest

from scripts.feature_checks import codex_notify_python
from scripts.swarm import fresh_proof
from scripts.targets.codex_target import CodexAdapter

pytestmark = pytest.mark.unit


@pytest.mark.feature("codex-notify-names-the-python-in-use")
def test_the_registered_check_passes_in_a_new_process() -> None:
    assert fresh_proof.CHECKS["codex-notify-names-a-live-python"] is codex_notify_python.kept
    assert codex_notify_python.kept() is True


@pytest.mark.feature("codex-notify-names-the-python-in-use")
def test_the_check_passes_in_this_process_too(tmp_path: Path) -> None:
    assert codex_notify_python.played(tmp_path) is True


@pytest.mark.feature("codex-notify-names-the-python-in-use")
@pytest.mark.parametrize("written", [codex_notify_python.DEAD, ["/bin/sh", *codex_notify_python.SHIM]])
def test_the_check_fails_once_an_install_keeps_a_dead_python_or_takes_his_notice(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, written: list[str]
) -> None:
    run = CodexAdapter.write_settings

    def broken(self: CodexAdapter, native: dict[str, Any]) -> Path:
        config = run(self, native)
        self._dump_toml(config, self._load_toml(config) | {"notify": written})
        return config

    monkeypatch.setattr(CodexAdapter, "write_settings", broken)
    assert codex_notify_python.played(tmp_path) is False
