from pathlib import Path
from shutil import copytree, ignore_patterns

import pytest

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


@pytest.mark.feature("shared-fastmcp-rule-session-check")
def test_registered_check_renders_all_package_homes() -> None:
    assert CHECK in fresh_proof.CHECKS
    assert fresh_proof.CHECKS[CHECK]()


@pytest.mark.feature("shared-fastmcp-rule-session-check")
@pytest.mark.parametrize("role", ROLES)
def test_registered_check_refuses_an_old_name_in_any_role(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, role: str
) -> None:
    from scripts.feature_checks import shared_fastmcp_rule

    package = copytree(PACKAGE, tmp_path / "package", ignore=ignore_patterns("__pycache__", "*.pyc", "*.pyo"))
    source = package / "roles" / role / "CLAUDE.md"
    source.write_text(f"{source.read_text()}\nresource_read\n")
    monkeypatch.setattr(shared_fastmcp_rule, "PACKAGE", package)
    assert not fresh_proof.CHECKS[CHECK]()


@pytest.mark.feature("shared-fastmcp-rule-session-check")
@pytest.mark.parametrize("fault", ["missing", "duplicate", *OLD])
def test_registered_check_refuses_damaged_start_text(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, fault: str
) -> None:
    from scripts.feature_checks import shared_fastmcp_rule

    package = copytree(PACKAGE, tmp_path / "package", ignore=ignore_patterns("__pycache__", "*.pyc", "*.pyo"))
    source = (
        package / "roles" / ROLES[-1] / "CLAUDE.md"
        if fault == "duplicate"
        else package / "rules" / "agentihooks-toolbelt.md"
    )
    text = source.read_text()
    if fault == "missing":
        text = text.replace(HEADING, "")
    else:
        text += f"\n{HEADING if fault == 'duplicate' else fault}\n"
    source.write_text(text)
    monkeypatch.setattr(shared_fastmcp_rule, "PACKAGE", package)
    assert not fresh_proof.CHECKS[CHECK]()
