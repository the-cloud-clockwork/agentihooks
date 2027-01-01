"""The Chromium build of the browser server is checked and installed in the environment that starts the server."""

import os
from pathlib import Path

import pytest

from scripts import deps_preflight
from scripts.feature_checks import browser_build
from scripts.profiles import browser, mcp_browser
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit

MISSING, PRESENT, ABSENT, BROKEN = "missing", "present", "absent", "broken"
INSTALLED = "install chromium 1\n"
COMMAND, SYSTEM = "command", "system"


@pytest.fixture
def named(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> dict[str, str]:
    """How the messages name the Python of the installed agentihooks command and the system one, whose playwrights
    name different builds."""
    monkeypatch.setattr(mcp_browser, "missing", lambda: False)
    for name, state in zip((COMMAND, SYSTEM), request.param, strict=True):
        build = tmp_path / "builds" / name / "chrome"
        if state == PRESENT:
            build.parent.mkdir(parents=True)
            build.touch()
        browser_build.stand_in(tmp_path / name, None if state == ABSENT else build)
        if state == BROKEN:
            python = tmp_path / name / "bin" / "python3"
            python.unlink()
            python.write_text("#!/bin/sh\necho playwright cannot start >&2\nexit 1\n")
            python.chmod(0o755)
    command = tmp_path / COMMAND / "bin"
    (command / "agentihooks").touch()
    link = Path.home() / ".local" / "bin" / "agentihooks"
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(command / "agentihooks")
    monkeypatch.setenv("PATH", f"{tmp_path / SYSTEM / 'bin'}{os.pathsep}{os.environ['PATH']}")
    return {COMMAND: str(command / "python"), SYSTEM: "python3"}


def installs(root: Path) -> dict[str, str]:
    logs = {name: root / name / browser_build.INSTALLS for name in (COMMAND, SYSTEM)}
    return {name: log.read_text() if log.exists() else "" for name, log in logs.items()}


def lacks(named: dict[str, str], lacking: list[str]) -> str:
    return "".join(f"deps browser: {named[name]} lacks its Chromium build\n" for name in lacking)


@pytest.mark.feature("browser-build-environment")
@pytest.mark.parametrize(
    ("named", "lacking"),
    [
        ((MISSING, PRESENT), [COMMAND]),
        ((PRESENT, MISSING), [SYSTEM]),
        ((MISSING, MISSING), [COMMAND, SYSTEM]),
        ((PRESENT, PRESENT), []),
        ((ABSENT, MISSING), [SYSTEM]),
        ((MISSING, ABSENT), [COMMAND]),
    ],
    indirect=["named"],
)
def test_the_build_is_judged_and_installed_only_in_the_environment_that_lacks_it(
    named: dict[str, str], lacking: list[str], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert browser.server_python() == named[COMMAND]
    assert deps_preflight.main(["browser", "--check"]) == bool(lacking)
    assert capsys.readouterr().out == lacks(named, lacking)
    assert deps_preflight.main(["browser"]) == 0
    assert installs(tmp_path) == {name: INSTALLED if name in lacking else "" for name in (COMMAND, SYSTEM)}
    assert deps_preflight.main(["browser", "--check"]) == 0


@pytest.mark.feature("browser-build-environment")
@pytest.mark.parametrize("named", [(MISSING, BROKEN)], indirect=True)
def test_a_broken_system_python_is_named_and_leaves_the_repair_of_the_server_alone(
    named: dict[str, str], tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert deps_preflight.main(["browser"]) == 1
    said = capsys.readouterr()
    assert said.out == lacks(named, [SYSTEM])
    assert "playwright cannot start" in said.err
    assert installs(tmp_path) == {COMMAND: INSTALLED, SYSTEM: ""}


@pytest.mark.feature("browser-build-environment")
@pytest.mark.parametrize("named", [(MISSING, PRESENT)], indirect=True)
def test_a_playwright_on_the_python_path_of_the_shell_does_not_stand_for_the_one_of_the_server(
    named: dict[str, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("PYTHONPATH", str(next((tmp_path / SYSTEM).glob("lib/python*/site-packages"))))
    assert deps_preflight.main(["browser", "--check"]) == 1
    assert capsys.readouterr().out == lacks(named, [COMMAND])


@pytest.mark.feature("browser-build-environment")
@pytest.mark.parametrize("named", [(ABSENT, ABSENT)], indirect=True)
@pytest.mark.parametrize("argv", [["browser"], ["browser", "--check"]])
def test_no_playwright_in_either_environment_fails(
    named: dict[str, str], argv: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    assert deps_preflight.main(argv) == 1
    assert capsys.readouterr().err == f"deps browser: neither {named[COMMAND]} nor python3 has the playwright package\n"


@pytest.mark.feature("browser-build-environment")
def test_only_the_browser_action_takes_the_check_flag() -> None:
    with pytest.raises(SystemExit):
        deps_preflight.main(["mark-changed", "--check"])


@pytest.mark.feature("browser-build-environment")
def test_the_fresh_session_check_plays_the_two_environments(monkeypatch: pytest.MonkeyPatch) -> None:
    check = fresh_proof.CHECKS["browser-build-environment"]
    assert check is browser_build.judged
    assert check()
    monkeypatch.setattr(browser, "server_python", lambda: "python3")
    assert not check()
