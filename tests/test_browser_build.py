"""The Chromium build of the browser server is checked and installed in the environment that starts the server."""

import os
from pathlib import Path

import pytest

from scripts import deps_preflight
from scripts.feature_checks import browser_build
from scripts.profiles import browser
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit

MISSING, PRESENT, ABSENT = "missing", "present", "absent"
INSTALLED = "install chromium 1\n"


@pytest.fixture
def pythons(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest) -> dict[str, Path]:
    """The Python of the installed agentihooks command and the system one, whose playwrights name different builds."""
    made = {
        "command": tmp_path / "tools" / "agentihooks" / "bin" / "python",
        "system": tmp_path / "system" / "python3",
    }
    for (name, python), state in zip(made.items(), request.param, strict=True):
        build = tmp_path / "builds" / name / "chrome"
        if state == PRESENT:
            build.parent.mkdir(parents=True)
            build.touch()
        browser_build.stand_in(python, None if state == ABSENT else build)
    command = made["command"].with_name("agentihooks")
    command.touch()
    link = Path.home() / ".local" / "bin" / "agentihooks"
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(command)
    monkeypatch.setenv("PATH", f"{made['system'].parent}{os.pathsep}{os.environ['PATH']}")
    return made


def installs(python: Path) -> str:
    log = python.with_name(browser_build.INSTALLS)
    return log.read_text() if log.exists() else ""


@pytest.mark.feature("browser-build-environment")
@pytest.mark.parametrize(
    ("pythons", "lacking"),
    [
        ((MISSING, PRESENT), ["command"]),
        ((PRESENT, MISSING), ["system"]),
        ((MISSING, MISSING), ["command", "system"]),
        ((PRESENT, PRESENT), []),
        ((ABSENT, MISSING), ["system"]),
        ((MISSING, ABSENT), ["command"]),
    ],
    indirect=["pythons"],
)
def test_the_build_is_judged_and_installed_only_in_the_environment_that_lacks_it(
    pythons: dict[str, Path], lacking: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    assert browser.spec()["command"] == str(pythons["command"])
    assert deps_preflight.main(["browser", "--check"]) == bool(lacking)
    assert capsys.readouterr().out == "".join(
        f"deps browser: {pythons['command'] if name == 'command' else 'python3'} lacks its Chromium build\n"
        for name in lacking
    )
    assert deps_preflight.main(["browser"]) == 0
    assert {name: installs(python) for name, python in pythons.items()} == {
        name: INSTALLED if name in lacking else "" for name in pythons
    }
    assert deps_preflight.main(["browser", "--check"]) == 0


@pytest.mark.feature("browser-build-environment")
@pytest.mark.parametrize("pythons", [(ABSENT, ABSENT)], indirect=True)
@pytest.mark.parametrize("argv", [["browser"], ["browser", "--check"]])
def test_no_playwright_in_either_environment_fails(
    pythons: dict[str, Path], argv: list[str], capsys: pytest.CaptureFixture[str]
) -> None:
    assert deps_preflight.main(argv) == 1
    assert (
        capsys.readouterr().err
        == f"deps browser: neither {pythons['command']} nor python3 has the playwright package\n"
    )


@pytest.mark.feature("browser-build-environment")
def test_only_the_browser_action_takes_the_check_flag() -> None:
    with pytest.raises(SystemExit):
        deps_preflight.main(["mark-changed", "--check"])


@pytest.mark.feature("browser-build-environment")
def test_the_fresh_session_check_plays_the_two_environments(monkeypatch: pytest.MonkeyPatch) -> None:
    check = fresh_proof.CHECKS["browser-build-environment"]
    assert check is browser_build.judged
    assert check()
    monkeypatch.setattr(browser, "spec", lambda: {"command": "python3"})
    assert not check()
