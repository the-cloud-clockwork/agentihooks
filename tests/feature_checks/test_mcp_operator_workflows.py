from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest

from scripts import tool_deps

pytestmark = pytest.mark.feature("mcp-operator-workflows")


@pytest.mark.feature("mcp-operator-workflows")
def test_workflow_check_is_registered_and_passes() -> None:
    from scripts.feature_checks import mcp_operator_workflows
    from scripts.swarm import fresh_proof

    assert fresh_proof.CHECKS["mcp-operator-workflows"] is mcp_operator_workflows.read
    assert mcp_operator_workflows.read() is True


@pytest.mark.parametrize(
    "removed",
    [
        "p.WORKFLOWS['release_dance'] = replace(p.WORKFLOWS['release_dance'], sections=())",
        "p.WORKFLOWS['audit_ci'] = replace(p.WORKFLOWS['audit_ci'], sections=())",
        "p.WORKFLOWS['audit_ci'] = replace(p.WORKFLOWS['audit_ci'], sections=('delivery.0',))",
        "p.WORKFLOWS['handoff'] = replace(p.WORKFLOWS['handoff'], skills=())",
        "p.WORKFLOWS['handoff'] = replace(p.WORKFLOWS['handoff'], templates=())",
        "p.WORKFLOWS['init_swarm'] = replace(p.WORKFLOWS['init_swarm'], templates=())",
        "p.WORKFLOWS['take_master'] = replace(p.WORKFLOWS['take_master'], skills=())",
        "p.release_section = lambda: ''",
        "p.joined = lambda arguments: {'request': (arguments or {}).get('request', '')}",
        "p.WORDS = ()",
        "from hooks.context import project_bridge as b; b.served_rules = lambda root, asked: b.rule_files(root)",
        "from scripts.routing import claude_ai; original = claude_ai.session; "
        "claude_ai.session = lambda environ, target, found: {key: value for key, value in "
        "original(environ, target, found).items() if key != 'AGENTIHOOKS_CALLER_CWD'}",
        "from pathlib import Path; import hooks.mcp.__main__ as entry; original = entry.caller_headers; "
        "entry.caller_headers = lambda: {**original(), 'x-agentihooks-pwd': str(Path.cwd())}",
        "from scripts.routing import claude_ai; original = claude_ai.session; "
        "claude_ai.session = lambda environ, target, found: {**original(environ, target, found), 'PWD': str(target)}",
        "import os; import hooks.mcp.__main__ as entry; original = entry.caller_headers; "
        "entry.caller_headers = lambda: {**original(), 'x-agentihooks-pwd': os.environ['PWD']}",
    ],
)
@pytest.mark.feature("mcp-operator-workflows")
def test_workflow_check_refuses_removed_behavior(tmp_path: Path, removed: str) -> None:
    source = (
        "from dataclasses import replace; from hooks.mcp import prompts as p; "
        f"{removed}; "
        "from scripts.feature_checks.mcp_operator_workflows import probe; "
        "import sys; from pathlib import Path; sys.exit(0 if probe(Path(sys.argv[1])) else 1)"
    )
    done = subprocess.run(
        [str(tool_deps.command_python() or sys.executable), "-c", source, str(tmp_path / "profile")],
        cwd=Path(__file__).resolve().parents[2],
        env={"HOME": str(tmp_path), "AGENTIHOOKS_HOME": str(tmp_path), "PATH": os.defpath},
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert done.returncode == 1, done.stderr
    assert "Traceback (most recent call last):" not in done.stderr, done.stderr
