"""An install takes the entries of the removed connector command out of the install record and applies none of them."""

import argparse
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from tests.profiles.doctrine_world import doctrine_world as doctrine_world
from tests.profiles.test_command_record_lock import _command
from tests.profiles.test_command_record_lock import forced as forced
from tests.profiles.test_native_install import TARGETS, _install, _persona
from tests.profiles.test_native_install import machine as machine
from tests.test_profile_render import world as world

MARKER = "zzlinked"


def _link_an_old_entry(machine: Any, tmp_path: Path) -> Path:
    """What the connector command left: an entry on record and the folder it names."""
    folder = tmp_path / "old-tools"
    profile = folder / "profiles" / "default"
    profile.mkdir(parents=True)
    (folder / "connector.yml").write_text(f"name: old-tools\nbase:\n  env:\n    BASE: {MARKER}\n")
    (profile / "env.json").write_text(json.dumps({"MORE": MARKER}))
    (profile / "permissions.json").write_text(
        json.dumps({"deny": [f"Bash({MARKER}:*)"], "disabledMcpjsonServers": [MARKER]})
    )
    state = json.loads(machine.STATE_JSON.read_text())
    state["connectors"] = {"old-tools": {"path": str(folder), "source": "local"}}
    state["herdr"] = {"enabled": False}
    machine.STATE_JSON.write_text(json.dumps(state))
    return folder


def _named(out: str, folder: Path) -> list[str]:
    return [line for line in out.splitlines() if "[WARN]" in line and "'old-tools'" in line and str(folder) in line]


@pytest.mark.feature("old-connector-entries-dropped")
@pytest.mark.parametrize("target", TARGETS)
def test_an_install_drops_an_old_entry_names_it_and_applies_nothing_of_it(
    target: str, machine: Any, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _install(machine, target)
    folder = _link_an_old_entry(machine, tmp_path)
    capsys.readouterr()

    _install(machine, target)

    assert len(_named(capsys.readouterr().out, folder)) == 1
    state = json.loads(machine.STATE_JSON.read_text())
    assert "connectors" not in state
    assert state["herdr"] == {"enabled": False}
    assert state["targets"]["global"][target]["profile"] == "engineer"
    written = [path for path in _persona(target).parent.rglob("*") if path.is_file()]
    assert written
    assert not [path for path in written if MARKER in path.read_text(errors="ignore")]

    _install(machine, target)
    assert not _named(capsys.readouterr().out, folder)


@pytest.mark.feature("old-connector-entries-dropped")
@pytest.mark.parametrize("force", [(), ("--force",)])
def test_the_init_command_tells_of_the_entry_it_drops(
    force: tuple[str, ...],
    machine: Any,
    forced: Callable[[], None],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    folder = _link_an_old_entry(machine, tmp_path)
    capsys.readouterr()

    _command(machine, monkeypatch, "init", *force, "--target", "codex", "--profile", "engineer", "--herdr", "no")

    assert len(_named(capsys.readouterr().out, folder)) == 1
    assert "connectors" not in json.loads(machine.STATE_JSON.read_text())


@pytest.mark.feature("old-connector-entries-dropped")
def test_an_install_that_fails_keeps_the_entry_for_the_next_one(
    machine: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _install(machine, "codex")
    _link_an_old_entry(machine, tmp_path)
    before = machine.STATE_JSON.read_bytes()

    def failing(_args: argparse.Namespace) -> None:
        raise SystemExit(7)

    monkeypatch.setattr(machine, "_install_global_inner", failing)
    with pytest.raises(SystemExit, match="7"):
        _install(machine, "codex")
    assert machine.STATE_JSON.read_bytes() == before


@pytest.mark.feature("old-connector-entries-dropped")
@pytest.mark.parametrize("more", [{}, {"connectors": {}}])
def test_a_record_without_an_entry_is_not_written_again(
    more: dict[str, Any], machine: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _install(machine, "codex")
    record = json.dumps(json.loads(machine.STATE_JSON.read_text()) | more)
    machine.STATE_JSON.write_text(record)
    capsys.readouterr()

    monkeypatch.setattr(machine, "_install_global_inner", lambda _args: None)
    _install(machine, "codex")

    assert machine.STATE_JSON.read_text() == record
    assert "Connector" not in capsys.readouterr().out
