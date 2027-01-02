from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from scripts.doctrine import compile as compiler
from scripts.swarm import fresh_proof

CHECK = "shared-fastmcp-rule-once-per-home"
HEADING = "# FastMCP — Four Components, One Way (HARD RULE)"
PACKAGE = Path(__file__).resolve().parents[2] / "profiles" / "package"
ROLES = sorted(path.name for path in (PACKAGE / "roles").iterdir() if (path / "CLAUDE.md").is_file())
OLD = [
    "doctrine_read",
    "doctrine_lookup",
    "doctrine_index",
    "doctrine_brief",
    "resource_list",
    "resource_read",
    "prompt_get",
    "agentihooks doctrine read",
    "agentihooks doctrine index",
    "agentihooks doctrine lookup",
    "mcp__agentihooks__doctrine_read",
]


@pytest.mark.feature(CHECK)
def test_registered_check_renders_all_package_homes(monkeypatch: pytest.MonkeyPatch) -> None:
    original = compiler.compile
    seen: set[tuple[str, str]] = set()

    def compile_home(doctrine: Any, roles: Any, harness: str, **kwargs: Any) -> Any:
        seen.add((roles[0][0] if roles else "plain", harness))
        return original(doctrine, roles, harness, **kwargs)

    monkeypatch.setattr(compiler, "compile", compile_home)
    assert CHECK in fresh_proof.CHECKS
    assert fresh_proof.CHECKS[CHECK]()
    assert seen == {(role, harness) for role in [*ROLES, "plain"] for harness in ("claude", "codex")}


@pytest.mark.feature(CHECK)
@pytest.mark.parametrize("home", ["plain", ROLES[-1]])
@pytest.mark.parametrize("fault", ["missing", "duplicate", *OLD])
def test_registered_check_refuses_damaged_start_text(
    monkeypatch: pytest.MonkeyPatch, home: str, fault: str
) -> None:
    original = compiler.compile

    def damaged(doctrine: Any, roles: Any, harness: str, **kwargs: Any) -> Any:
        compiled = original(doctrine, roles, harness, **kwargs)
        if (roles[0][0] if roles else "plain") != home or harness != "codex":
            return compiled
        if fault == "missing":
            return replace(compiled, kernel=compiled.kernel.replace(HEADING, ""))
        return replace(compiled, role=f"{compiled.role}\n{HEADING if fault == 'duplicate' else fault}\n")

    monkeypatch.setattr(compiler, "compile", damaged)
    assert not fresh_proof.CHECKS[CHECK]()
