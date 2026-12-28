import runpy
import sys
from pathlib import Path

import pytest

from hooks.context import credential_guard as guard

pytestmark = pytest.mark.unit
ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.feature("credential-guard-shell-forms")
def test_non_shell_guard_imports_need_only_the_standard_library(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "tree_sitter", None)
    monkeypatch.setitem(sys.modules, "tree_sitter_bash", None)
    loaded = runpy.run_path(guard.__file__)
    assert loaded["decide"]({"tool_name": "Read", "tool_input": {"file_path": "main.py"}}) is None


@pytest.mark.feature("credential-guard-shell-forms")
def test_shell_commands_fail_closed_when_the_parser_is_missing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "tree_sitter", None)
    monkeypatch.setitem(sys.modules, "tree_sitter_bash", None)
    refusal = guard.decide({"tool_name": "Bash", "tool_input": {"command": "printf safe"}})
    assert refusal and "parser" in refusal


@pytest.mark.parametrize(
    "requirements", ["docker/swarm/requirements.lock", "docker/swarm-node/requirements.lock", "hooks/requirements.txt"]
)
@pytest.mark.feature("credential-guard-shell-forms")
def test_each_hook_runtime_declares_the_pinned_bash_parser(requirements: str) -> None:
    pins = (ROOT / requirements).read_text().splitlines()
    assert any(line.startswith("tree-sitter==0.26.0") for line in pins)
    assert any(line.startswith("tree-sitter-bash==0.25.1") for line in pins)
