"""The fresh session check of the Codex start file limit answers no once an install or a removal takes his value."""

from typing import Any
from unittest.mock import Mock

import pytest

from scripts.feature_checks import codex_limit_owner
from scripts.swarm import fresh_proof
from scripts.targets import _common
from scripts.targets.codex_target import CodexAdapter, codex_home

pytestmark = pytest.mark.unit


@pytest.mark.feature("codex-start-file-limit-owner")
def test_the_registered_check_passes_and_leaves_the_real_home_alone(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    record = Mock(side_effect=AssertionError("the check reads the install record of this machine"))
    monkeypatch.setattr(_common._install_module(), "_load_state", record)
    assert fresh_proof.CHECKS["codex-limit-keeps-his-value"] is codex_limit_owner.kept
    assert codex_limit_owner.kept() is True
    assert not codex_home().exists()
    assert capsys.readouterr().out == ""


@pytest.mark.feature("codex-start-file-limit-owner")
@pytest.mark.parametrize("step", ["write_instructions", "teardown"])
@pytest.mark.parametrize("value", [None, codex_limit_owner.LEAST])
def test_the_check_fails_once_a_step_always_writes_or_always_removes_the_limit(
    monkeypatch: pytest.MonkeyPatch, step: str, value: int | None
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
    assert codex_limit_owner.kept() is False


@pytest.mark.feature("codex-start-file-limit-owner")
def test_the_check_fails_once_the_record_is_lost(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(CodexAdapter, "_take_managed", classmethod(lambda cls, home, doc: {}))
    assert codex_limit_owner.kept() is False
