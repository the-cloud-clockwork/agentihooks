"""Each command that changes the install record waits for the install beside it, and that install loses no entry."""

import argparse
import json
import signal
import subprocess
import sys
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from scripts import deps_preflight, herdr_setup, install, reinstall_snapshot
from scripts.platform_compat import reentrant_file_lock
from scripts.swarm_ledger import ledger_ca
from scripts.targets import claude_target
from tests.profiles.doctrine_world import doctrine_world as doctrine_world
from tests.profiles.test_native_install import KILLED_INSTALL, _ends, _install, _install_beside_the_first_save
from tests.profiles.test_native_install import machine as machine
from tests.test_profile_render import world as world
from tests.test_reinstall_snapshot import _cleaned, _old_install, _quiet_daemon

ROOT = Path(__file__).resolve().parents[2]


def _command(machine: Any, monkeypatch: pytest.MonkeyPatch, *words: str) -> None:
    monkeypatch.setattr(sys, "argv", ["agentihooks", *words])
    machine.main()


def _connector(folder: Path) -> Path:
    folder.mkdir()
    (folder / "connector.yml").write_text("name: mine\n")
    return folder


def _connector_link(machine: Any, _monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Callable[[], object]:
    folder = _connector(tmp_path / "connector")
    return lambda: machine._connector_link(folder)


def _connector_unlink(machine: Any, _monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Callable[[], object]:
    machine._connector_link(_connector(tmp_path / "connector"))
    return lambda: machine._connector_unlink("mine")


def _servers(tmp_path: Path) -> Path:
    file = tmp_path / "servers.json"
    file.write_text(json.dumps({"mcpServers": {"mine": {"command": "mine"}}}))
    return file


def _servers_add(machine: Any, _monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Callable[[], object]:
    file = _servers(tmp_path)
    return lambda: machine.manage_user_mcp(file)


def _servers_remove(machine: Any, _monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Callable[[], object]:
    file = _servers(tmp_path)
    machine.manage_user_mcp(file)
    return lambda: machine.manage_user_mcp(file, uninstall=True)


def _servers_folder(machine: Any, _monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Callable[[], object]:
    return lambda: machine._state_set_mcp_lib(tmp_path)


def _prune(machine: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Callable[[], object]:
    machine.manage_user_mcp(_servers(tmp_path))
    monkeypatch.setattr(machine, "_get_managed_mcp_names", lambda: {"agentihooks"})
    return lambda: _command(machine, monkeypatch, "prune")


def _moved(machine: Any, tmp_path: Path) -> Path:
    moved = tmp_path / "moved"
    (moved / "repo" / ".git").mkdir(parents=True)
    known = json.loads(machine._CLAUDE_JSON.read_text())
    known["projects"]["/gone/repo"] = {"mine": True}
    machine._CLAUDE_JSON.write_text(json.dumps(known))
    return moved


def _migrate(machine: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Callable[[], object]:
    moved = _moved(machine, tmp_path)
    return lambda: _command(machine, monkeypatch, "migrate", str(moved))


def _refresh_rules(machine: Any, _monkeypatch: pytest.MonkeyPatch, _tmp_path: Path) -> Callable[[], object]:
    _install(machine, "claude")
    home = Path.home() / ".claude"
    return lambda: claude_target.refresh_rules(home / "rules", home / "CLAUDE.md", home / "CLAUDE.local.md", False)


def _plain_init(machine: Any, monkeypatch: pytest.MonkeyPatch, **options: object) -> Callable[[], object]:
    monkeypatch.setattr(machine, "install_global", lambda _args: None)
    monkeypatch.setattr(machine, "_rerender_profile_homes", lambda _target: None)
    monkeypatch.setattr(deps_preflight, "ensure", lambda **_k: 0)
    arguments = argparse.Namespace(profile="engineer", install_target="codex", **options)
    return lambda: machine.cmd_init_unified(arguments)


def _init_link(machine: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Callable[[], object]:
    folder = tmp_path / "linked"
    folder.mkdir()
    (folder / "profile.yml").write_text("name: linked\n")
    return _plain_init(machine, monkeypatch, link_profile=[f"linked={folder}"])


def _init_rename(machine: Any, monkeypatch: pytest.MonkeyPatch, _tmp_path: Path) -> Callable[[], object]:
    state = machine._load_state()
    state["targets"]["global"]["claude"] = {"profile": "colt"}
    machine._save_state(state)
    return _plain_init(machine, monkeypatch)


COMMANDS = {
    "connector link": (_connector_link, lambda state: "mine" in state["connectors"]),
    "connector unlink": (_connector_unlink, lambda state: "mine" not in state["connectors"]),
    "tool servers add": (_servers_add, lambda state: len(state["mcpFiles"]) == 1),
    "tool servers remove": (_servers_remove, lambda state: state["mcpFiles"] == []),
    "tool servers folder": (_servers_folder, lambda state: bool(state["mcpLibPath"])),
    "prune": (_prune, lambda state: "mine" not in state["managed_mcp_servers"]),
    "migrate": (_migrate, lambda state: any(name.endswith("/moved/repo") for name in state["targets"]["projects"])),
    "refresh rules": (_refresh_rules, lambda state: any("rule_sources" in row for row in state["managed_links"])),
    "init with a linked profile": (_init_link, lambda state: state["linked_profiles"][0]["name"] == "linked"),
    "init that renames": (_init_rename, lambda state: state["targets"]["global"]["claude"]["profile"] == "anton"),
}


@pytest.mark.feature("every-command-record-lock")
@pytest.mark.parametrize("name", COMMANDS)
def test_a_command_beside_an_install_loses_no_entry(
    name: str, machine: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    prepare, changed = COMMANDS[name]
    _install(machine, "codex")
    command = prepare(machine, monkeypatch, tmp_path)
    project = tmp_path / "project"
    beside = _install_beside_the_first_save(machine, monkeypatch, project)

    command()
    beside.join(30)

    assert not beside.is_alive()
    state = json.loads(machine.STATE_JSON.read_text())
    assert str(project.resolve()) in state["targets"]["projects"]
    assert changed(state)


def _old_record(machine: Any) -> bytes:
    """The record of one Codex install, with the Claude install in the flat shape from before Codex."""
    _install(machine, "codex")
    state = json.loads(machine.STATE_JSON.read_text())
    state["targets"]["global"] |= {"path": "/old/.claude", "profile": "engineer"}
    machine.STATE_JSON.write_text(json.dumps(state))
    return machine.STATE_JSON.read_bytes()


@pytest.mark.feature("install-record-reader-writes-nothing")
@pytest.mark.parametrize(
    ("words", "told"),
    [
        (("--query",), "engineer (global)\ncodex: engineer (global)\n"),
        (("--list-profiles",), "  engineer ("),
        (("link-profile", "list"), "inked profiles"),
    ],
)
def test_a_command_that_only_reads_leaves_an_old_record_alone(
    words: tuple[str, ...],
    told: str,
    machine: Any,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    old = _old_record(machine)
    _command(machine, monkeypatch, *words)
    assert told in capsys.readouterr().out
    assert machine.STATE_JSON.read_bytes() == old


@pytest.mark.feature("install-record-reader-writes-nothing")
def test_a_reader_of_an_old_record_beside_an_install_loses_no_entry(
    machine: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _old_record(machine)
    project = tmp_path / "project"
    project.mkdir()
    arguments = argparse.Namespace(path=str(project), profile="engineer")
    beside = threading.Thread(target=machine.install_project, args=(arguments,), daemon=True)
    migrate = machine._migrate_targets_shape

    def migrate_then_let_the_install_finish(state: dict[str, Any]) -> bool:
        changed = migrate(state)
        if beside.ident is None:
            beside.start()
            beside.join(30)
        return changed

    monkeypatch.setattr(machine, "_migrate_targets_shape", migrate_then_let_the_install_finish)
    machine.query_active_profile()

    assert not beside.is_alive()
    assert str(project.resolve()) in json.loads(machine.STATE_JSON.read_text())["targets"]["projects"]


@pytest.mark.feature("install-record-reader-writes-nothing")
def test_an_install_writes_an_old_record_in_the_new_shape(machine: Any, tmp_path: Path) -> None:
    _old_record(machine)
    project = tmp_path / "project"
    project.mkdir()
    machine.install_project(argparse.Namespace(path=str(project), profile="engineer"))
    records = json.loads(machine.STATE_JSON.read_text())["targets"]["global"]
    assert records.keys() == {"claude", "codex"}
    assert records["claude"] == {"path": "/old/.claude", "profile": "engineer"}


@pytest.fixture
def forced(machine: Any, monkeypatch: pytest.MonkeyPatch) -> Callable[[], None]:
    """A forced init of Codex from the command line, without the steps that reach the network or a service."""
    monkeypatch.setattr(machine._mcp_daemon_module(), "stop", lambda: False)
    monkeypatch.setattr(reinstall_snapshot, "_running_daemon", lambda: None)
    monkeypatch.setattr(deps_preflight, "ensure", lambda **_k: 0)
    monkeypatch.setattr(ledger_ca, "install", lambda: "")
    _install(machine, "codex")
    words = ("init", "--force", "--target", "codex", "--profile", "engineer", "--herdr", "no")
    return lambda: _command(machine, monkeypatch, *words)


def _refused(machine: Any) -> bool:
    """Whether another thread is refused the install lock now."""
    refused: list[bool] = []

    def attempt() -> None:
        try:
            with machine._sync_lock(blocking=False):
                refused.append(False)
        except BlockingIOError:
            refused.append(True)

    trying = threading.Thread(target=attempt)
    trying.start()
    trying.join()
    return refused[0]


@pytest.mark.feature("every-command-record-lock")
def test_a_forced_init_beside_an_install_loses_no_entry(
    machine: Any, forced: Callable[[], None], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    project = tmp_path / "project"
    beside = _install_beside_the_first_save(machine, monkeypatch, project)

    forced()
    beside.join(30)

    assert not beside.is_alive()
    targets = json.loads(machine.STATE_JSON.read_text())["targets"]
    assert list(targets["projects"]) == [str(project.resolve())]
    assert targets["global"]["codex"]["profile"] == "engineer"


@pytest.mark.feature("every-command-record-lock")
def test_a_failed_forced_init_puts_the_old_install_back_before_the_install_beside_it(
    machine: Any, forced: Callable[[], None], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    project = tmp_path / "project"
    project.mkdir()
    arguments = argparse.Namespace(path=str(project), profile="engineer")
    beside = threading.Thread(target=machine.install_project, args=(arguments,), daemon=True)

    def failing(_args: argparse.Namespace) -> None:
        beside.start()
        beside.join(2)
        assert beside.is_alive()
        raise SystemExit(7)

    monkeypatch.setattr(machine, "install_global", failing)
    with pytest.raises(SystemExit, match="7"):
        forced()
    beside.join(30)

    assert not beside.is_alive()
    targets = json.loads(machine.STATE_JSON.read_text())["targets"]
    assert list(targets["projects"]) == [str(project.resolve())]
    assert targets["global"]["codex"]["profile"] == "engineer"


@pytest.mark.feature("every-command-record-lock")
def test_the_clean_step_leaves_the_lock_of_a_live_install(machine: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    _quiet_daemon(monkeypatch, machine)
    with machine._sync_lock():
        machine._clean_state_dir()
        assert _refused(machine)
    assert not _refused(machine)


@pytest.mark.feature("every-command-record-lock")
def test_a_forced_init_frees_the_lock_before_it_asks_about_herdr(
    machine: Any, forced: Callable[[], None], monkeypatch: pytest.MonkeyPatch
) -> None:
    refused: list[bool] = []
    monkeypatch.setattr(herdr_setup, "init_step", lambda *_a: refused.append(_refused(machine)))
    forced()
    assert refused == [False]


@pytest.mark.feature("every-command-record-lock")
def test_the_lock_of_a_killed_install_holds_no_forced_init(machine: Any, forced: Callable[[], None]) -> None:
    killed = subprocess.run([sys.executable, "-c", KILLED_INSTALL, str(machine._SYNC_LOCK_FILE)], cwd=ROOT, check=False)
    assert killed.returncode == -signal.SIGKILL
    assert machine._SYNC_LOCK_FILE.exists()
    assert _ends(forced)


@pytest.mark.feature("every-command-record-lock")
def test_a_command_inside_an_install_does_not_wait_for_itself(machine: Any, tmp_path: Path) -> None:
    folder = _connector(tmp_path / "connector")
    other_name = tmp_path / "other-name"
    other_name.symlink_to(machine.AGENTIHOOKS_STATE_DIR)
    refused: list[bool] = []

    def nested() -> None:
        with machine._sync_lock():
            machine._connector_link(folder)
            machine.manage_user_mcp(_servers(tmp_path))
            with reentrant_file_lock(other_name / "sync.lock", blocking=False):
                pass
            refused.append(_refused(machine))

    assert _ends(nested)
    assert refused == [True]
    assert not _refused(machine)


@pytest.mark.feature("every-command-record-lock")
def test_a_migration_that_only_shows_waits_for_no_install(
    machine: Any, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    moved = _moved(machine, tmp_path)
    with machine._sync_lock():
        assert _ends(lambda: _command(machine, monkeypatch, "migrate", str(moved), "--dry-run"))
    assert "[DRY RUN]" in capsys.readouterr().out


@pytest.mark.feature("every-command-record-lock")
def test_the_restore_of_a_killed_forced_init_waits_for_an_install(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _quiet_daemon(monkeypatch, install)
    _old_install(install, tmp_path)
    state, settings = install.AGENTIHOOKS_STATE_DIR, install.CLAUDE_HOME / "settings.json"
    old = settings.read_text()
    _cleaned(install)
    restored: list[int] = []
    of_a_hook = threading.Thread(target=lambda: restored.append(reinstall_snapshot.recover(state)))
    of_an_init = threading.Thread(target=lambda: restored.append(reinstall_snapshot.run(state, lambda: None)))
    with install._sync_lock():
        of_a_hook.start()
        of_a_hook.join(30)
        assert restored == [0]
        of_an_init.start()
        of_an_init.join(1)
        assert of_an_init.is_alive()
        assert not settings.exists()
    of_an_init.join(30)

    assert restored[1] > 0
    assert settings.read_text() == old
