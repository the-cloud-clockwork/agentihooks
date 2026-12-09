import subprocess
import tomllib
from pathlib import Path

import pytest

from scripts.ci_mutation.plan import touches_code
from scripts.ci_mutation.runner import prepare_workspace
from scripts.ci_mutation.scope import discover_changes, select_tests


@pytest.mark.feature("coverage-proxy-mutation-discovery")
def test_coverage_consumers_are_discovered_and_planned(tmp_path: Path) -> None:
    def git(*args: str) -> str:
        return subprocess.check_output(["git", *args], cwd=tmp_path, text=True).strip()

    git("init", "-q", "-b", "dev")
    git("config", "user.name", "fixture")
    git("config", "user.email", "fixture@example.com")
    source = tmp_path / ".github/coverage/proxy.py"
    source.parent.mkdir(parents=True)
    source.write_text("def timeout():\n    return 30\n")
    git("add", ".")
    git("commit", "-qm", "base")
    base = git("rev-parse", "HEAD")
    source.write_text("def timeout():\n    return 600\n")
    git("add", ".")
    git("commit", "-qm", "head")
    assert discover_changes(tmp_path, [base], "HEAD") == {".github/coverage/proxy.py": {2}}
    assert touches_code(tmp_path, base, "HEAD")


@pytest.mark.feature("coverage-proxy-mutation-discovery")
def test_proxy_dynamic_loader_tests_are_selected() -> None:
    root = Path(__file__).resolve().parents[1]
    assert "tests/test_sonar_coverage.py" in select_tests(root, Path(".github/coverage/proxy.py"))


@pytest.mark.feature("coverage-proxy-mutation-discovery")
def test_mutation_workspace_registers_the_real_coverage_consumers(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    (root / "pyproject.toml").write_text("[tool.pytest.ini_options]\n")
    source = root / ".github/coverage/proxy.py"
    source.parent.mkdir(parents=True)
    source.write_text("def timeout():\n    return 600\n")
    work = tmp_path / "work"
    work.mkdir()
    prepare_workspace(root, work, [".github/coverage/proxy.py"], [])
    config = tomllib.loads((work / "pyproject.toml").read_text())["tool"]["mutmut"]
    assert ".github/coverage/" in config["source_paths"]
    assert config["only_mutate"] == [".github/coverage/proxy.py"]
    assert (work / ".github/coverage/proxy.py").read_text() == source.read_text()
