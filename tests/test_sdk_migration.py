import tomllib
from importlib.metadata import version
from pathlib import Path

import pytest
import yaml
from packaging.requirements import Requirement
from packaging.version import Version

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.feature("sdk-two-httpx2-migration")
def test_the_sdk_stack_declares_httpx2_without_the_old_transport() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())
    requirements = {item.name: item for item in map(Requirement, project["project"]["dependencies"])}
    assert "httpx" not in requirements
    assert "httpx2" in requirements
    for package, lower, upper in (("fastmcp", "4.1", "5"), ("mcp", "2", "3")):
        assert Version(version(package)) in requirements[package].specifier
        assert Version(lower).major <= Version(version(package)).major < Version(upper).major
        assert Version(upper) not in requirements[package].specifier
    assert Version("2.5") in requirements["httpx2"].specifier


@pytest.mark.feature("sdk-two-httpx2-migration")
def test_the_wheel_smoke_imports_the_server_and_reports_both_sdk_versions() -> None:
    workflow = yaml.safe_load((ROOT / ".github/workflows/test.yml").read_text())
    steps = workflow["jobs"]["install-smoke"]["steps"]
    commands = "\n".join(step.get("run", "") for step in steps)
    assert "uv build --wheel" in commands
    assert "uv venv" in commands
    assert "import hooks.mcp" in commands
    assert "pip show" in commands and "mcp fastmcp" in commands
    assert "-I -" in commands


@pytest.mark.parametrize(
    ("workflow", "job"),
    [
        ("test.yml", "unit"),
        ("test.yml", "unit-rerun"),
        ("test.yml", "install-smoke"),
        ("feature-suite.yml", None),
        ("proofs.yml", None),
    ],
)
@pytest.mark.feature("sdk-two-httpx2-migration")
def test_ci_exercises_the_sdk_without_camelcase_compatibility(workflow: str, job: str | None) -> None:
    document = yaml.safe_load((ROOT / ".github/workflows" / workflow).read_text())
    scope = document["jobs"][job] if job is not None else document
    assert scope["env"]["FASTMCP_MCP_CAMELCASE_COMPAT"] == "false"
