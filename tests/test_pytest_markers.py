"""Every pytest marker a test module uses is registered, and the lab deselects the markers only Actions runs."""

import re
import tomllib
from pathlib import Path

import pytest

from scripts.ci_lab import expand_tests

ROOT = Path(__file__).resolve().parents[1]
ACTIONS_ONLY = ("network", "browser", "docker")
MARKING_LINE = re.compile(r"^\s*@?pytest\.mark\.|pytestmark\s*=|\bmarks\s*=")
MARK_NAME = re.compile(r"pytest\.mark\.([A-Za-z_]\w*)")


def _name(line: str) -> str:
    """Return the marker name a markers ini line registers."""
    return line.split(":", 1)[0].split("(", 1)[0].strip()


def _used() -> dict[str, set[str]]:
    """Return each marker name a decorator, pytestmark line, marker list line or marks argument line under tests uses,
    with the modules using it; a syntax tree walk finds the same names but takes about ten times as long."""
    used: dict[str, set[str]] = {}
    for path in sorted((ROOT / "tests").rglob("*.py")):
        for line in path.read_text().splitlines():
            if MARKING_LINE.search(line):
                for name in MARK_NAME.findall(line):
                    used.setdefault(name, set()).add(path.relative_to(ROOT).as_posix())
    return used


@pytest.mark.feature("lab-test-units-route-environment-tests")
def test_every_marker_a_test_module_uses_is_registered(pytestconfig: pytest.Config) -> None:
    registered = {_name(line) for line in pytestconfig.getini("markers")}

    unregistered = {name: sorted(paths) for name, paths in _used().items() if name not in registered}

    assert unregistered == {}


@pytest.mark.feature("lab-test-units-route-environment-tests")
def test_each_marker_the_lab_deselects_is_registered_in_pyproject() -> None:
    options = tomllib.loads((ROOT / "pyproject.toml").read_text())["tool"]["pytest"]["ini_options"]

    registered = {_name(line) for line in options["markers"]}

    assert set(ACTIONS_ONLY) <= registered


@pytest.mark.feature("lab-test-units-route-environment-tests")
def test_the_lab_invocation_deselects_every_actions_only_marker() -> None:
    invocation: list[str] = list(expand_tests.PYTEST_INVOCATION)

    assert invocation.count("-m") == 1
    assert invocation[invocation.index("-m") + 1] == " and ".join(f"not {name}" for name in ACTIONS_ONLY)
