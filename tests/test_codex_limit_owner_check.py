"""The fresh session check of the Codex start file limit answers no once an install or a removal takes his value."""

from pathlib import Path
from typing import Any

import pytest

from scripts.feature_checks import codex_limit_owner
from scripts.swarm import fresh_proof
from scripts.targets.codex_target import CodexAdapter

pytestmark = pytest.mark.unit


@pytest.mark.feature("codex-start-file-limit-owner")
def test_the_registered_check_passes_in_a_new_process() -> None:
    assert fresh_proof.CHECKS["codex-limit-keeps-his-value"] is codex_limit_owner.kept
    assert codex_limit_owner.kept() is True


@pytest.mark.feature("codex-start-file-limit-owner")
def test_the_check_passes_in_this_process_too(tmp_path: Path) -> None:
    assert codex_limit_owner.played(tmp_path) is True


@pytest.mark.feature("codex-start-file-limit-owner")
@pytest.mark.parametrize("step", ["write_instructions", "teardown"])
@pytest.mark.parametrize("value", [None, codex_limit_owner.LEAST])
def test_the_check_fails_once_a_step_always_writes_or_always_removes_the_limit(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, step: str, value: int | None
) -> None:
    run = getattr(CodexAdapter, step)

    def broken(self: CodexAdapter, *args: Any) -> None:
        run(self, *args)
        config = self.home() / "config.toml"
        doc = self._load_toml(config)
        doc.pop(codex_limit_owner.LIMIT, None)
        if value is not None:
            doc[codex_limit_owner.LIMIT] = value
        self._dump_toml(config, doc)

    monkeypatch.setattr(CodexAdapter, step, broken)
    assert codex_limit_owner.played(tmp_path) is False


@pytest.mark.feature("codex-start-file-limit-owner")
def test_the_check_fails_once_the_record_is_lost(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(CodexAdapter, "_take_managed", classmethod(lambda cls, home, doc: {}))
    assert codex_limit_owner.played(tmp_path) is False
