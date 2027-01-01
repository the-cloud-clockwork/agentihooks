import json
import os
import shutil
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from scripts.feature_checks import hive_unit_path
from scripts.hive import daemon
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit

PROGRAMS = ("ssh", "herdr", "git", "node", "npx", "uv", "claude", "codex", "gh", "kubectl")


def _program(folder: Path, name: str) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    (folder / name).write_text("#!/bin/sh\n")
    (folder / name).chmod(0o755)
    return folder


def _guard() -> Path:
    return Path.home() / ".agentihooks/profiles/.homes/engineer/ended/claude/rm-guard/abc"


def _path(text: str) -> list[str]:
    line = next(line for line in text.splitlines() if line.startswith('Environment="PATH='))
    return json.loads(line.partition("=")[2]).removeprefix("PATH=").replace("%%", "%").split(os.pathsep)


@pytest.mark.feature("hive-unit-own-path")
def test_the_unit_names_no_guard_folder_and_nothing_below_mnt(monkeypatch: pytest.MonkeyPatch) -> None:
    guard = _program(_guard(), "gws")
    monkeypatch.setenv("PATH", f"{guard}:/mnt/c/Windows:/mnt/data/bin:/mnt:/usr/bin:/bin")
    folders = _path(daemon.unit("/installed/bin/agentihooks"))
    assert str(guard) not in folders
    assert not [folder for folder in folders if folder.startswith("/mnt")]


@pytest.mark.feature("hive-unit-own-path")
def test_the_unit_leaves_out_a_folder_of_the_session_that_holds_no_program_of_the_service(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    session = _program(tmp_path / "session", "session-only")
    monkeypatch.setenv("PATH", f"{session}:relative/bin::/usr/bin")
    folders = _path(daemon.unit("/installed/bin/agentihooks"))
    assert str(session) not in folders
    assert all(Path(folder).is_absolute() for folder in folders)


@pytest.mark.parametrize("name", PROGRAMS)
@pytest.mark.feature("hive-unit-own-path")
def test_a_program_the_service_starts_is_found_in_the_folder_it_had(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, name: str
) -> None:
    monkeypatch.setattr("scripts.dependency_environment.SYSTEM_FOLDERS", (str(tmp_path / "system"),))
    tools = _program(tmp_path / "nvm/bin", name)
    monkeypatch.setenv("PATH", f"{_guard()}:{tools}")
    folders = _path(daemon.unit("/installed/bin/agentihooks"))
    assert shutil.which(name, path=os.pathsep.join(folders)) == str(tools / name)


@pytest.mark.feature("hive-unit-own-path")
def test_his_own_folders_come_before_the_system_ones(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", f"{_guard()}:/usr/bin")
    home = Path.home()
    assert _path(daemon.unit("/installed/bin/agentihooks"))[:6] == [
        "/installed/bin",
        str(home / ".local/bin"),
        str(home / ".cargo/bin"),
        "/usr/local/sbin",
        "/usr/local/bin",
        "/usr/sbin",
    ]
    assert _path(daemon.unit("/usr/bin/agentihooks"))[0] == str(home / ".local/bin")


@pytest.mark.feature("hive-unit-own-path")
def test_the_renewal_from_the_service_repairs_a_wrong_unit_and_then_writes_the_same_path(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    tools = _program(tmp_path / "nvm/bin", "gws")
    wrong = f"{_guard()}:{tools}:/usr/bin:/bin"
    unit, systemctl = tmp_path / "units" / daemon.UNIT, Mock(return_value=Mock(returncode=0))
    unit.parent.mkdir()
    unit.write_text(f'Environment="PATH={wrong}"\n')
    monkeypatch.setenv("PATH", wrong)
    assert daemon.install("/installed/bin/agentihooks", unit.parent, systemctl)
    repaired = unit.read_text()
    assert ".homes" not in repaired and str(tools) in _path(repaired)
    monkeypatch.setenv("PATH", os.pathsep.join(_path(repaired)))
    assert daemon.install("/installed/bin/agentihooks", unit.parent, systemctl)
    assert unit.read_text() == repaired


@pytest.mark.feature("hive-unit-own-path")
def test_the_real_folder_of_a_linked_node_is_named_beside_a_system_node_and_kept_by_the_renewal(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    system, managed = _program(tmp_path / "system", "node"), _program(tmp_path / "nvm/bin", "node")
    tools, links = _program(tmp_path / "tools", "herdr"), tmp_path / "links"
    links.mkdir()
    (links / "node").symlink_to(managed / "node")
    monkeypatch.setattr("scripts.dependency_environment.SYSTEM_FOLDERS", (str(system),))
    monkeypatch.setenv("PATH", f"{tools}:{links}")
    written = _path(daemon.unit("/installed/bin/agentihooks"))
    assert written[-2:] == [str(managed), str(tools)]
    monkeypatch.setenv("PATH", os.pathsep.join(written))
    assert _path(daemon.unit("/installed/bin/agentihooks")) == written


@pytest.mark.feature("hive-unit-own-path")
def test_the_registered_check_fails_on_a_unit_that_copies_the_path() -> None:
    assert fresh_proof.CHECKS["hive-unit-own-path"] is hive_unit_path.own_path
    assert hive_unit_path.own_path()
    with patch.object(daemon, "unit", lambda binary: f'Environment="PATH={os.environ["PATH"]}"\n'):
        assert not hive_unit_path.own_path()
    with patch.object(daemon, "unit", lambda binary: 'Environment="PATH=/usr/bin"\n'):
        assert not hive_unit_path.own_path()


@pytest.mark.feature("hive-unit-own-path")
def test_the_registered_check_fails_on_a_unit_that_keeps_a_guard_folder_for_the_program_it_holds() -> None:
    with patch("scripts.dependency_environment._lasting", lambda folder: not folder.startswith("/mnt")):
        assert not hive_unit_path.own_path()


@pytest.mark.parametrize("left_out", [0, 1], ids=["names-mnt", "names-the-guard-folder"])
@pytest.mark.feature("hive-unit-own-path")
def test_the_registered_check_fails_on_a_unit_that_names_one_wrong_folder(left_out: int) -> None:
    def unit(binary: str) -> str:
        folders = os.environ["PATH"].split(os.pathsep)
        del folders[left_out]
        return f'Environment="PATH={os.pathsep.join(folders)}"\n'

    with patch.object(daemon, "unit", unit):
        assert not hive_unit_path.own_path()
