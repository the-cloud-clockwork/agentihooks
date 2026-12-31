"""Live check that the installed scheduler service keeps one supervisor per store of a machine and that an install from
a private home leaves the machine's timers alone, asked with folders and a store address of its own."""

import subprocess
from collections.abc import Callable
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock, patch

STORE = {
    "AGENTIHOOKS_DEPLOYMENT": "distributed",
    "AGENTIHOOKS_HIVE_ID": "probe",
    "AGENTIHOOKS_SWARM_STORE": "records",
    "AGENTIHOOKS_BUS": "nats",
    "AGENTIHOOKS_BUS_URL": "nats://probe.invalid:4222",
}
OTHER = {**STORE, "AGENTIHOOKS_BUS_URL": "nats://probe.invalid:4333"}


def _worktree_is_not_installed(folder: Path) -> bool:
    from scripts.scheduler import service

    (folder / ".git").write_text("gitdir: /probe\n")
    with patch.object(service, "ROOT", folder), patch("scripts.install.install_root", return_value=folder):
        return not service.installed()


def _second_ends(folder: Path) -> bool:
    """Whether a caller and a supervisor of another home stand back from a live one, and from none on another store."""
    from scripts.scheduler import service

    spawn = Mock()
    processes = SimpleNamespace(Popen=spawn, DEVNULL=subprocess.DEVNULL)
    ended = Event()
    ended.set()
    with (
        patch.object(service, "real_home", return_value=folder),
        patch.object(service, "runtime_dir", return_value=folder / "caller"),
        patch.object(service, "installed", return_value=True),
        patch.object(service, "subprocess", processes),
        patch.object(service, "build", return_value="probe"),
        patch.dict("os.environ", {**STORE, "AGENTIHOOKS_OWNED_REGISTRY_HOME": str(folder / "registry")}, clear=True),
    ):
        with service.store_lock():
            if service.ensure_running(STORE) or spawn.called or not service.ensure_running(OTHER):
                return False
            try:
                service.supervise(ended)
            except service.AlreadyRunning:
                pass
            else:
                return False
        return service.ensure_running(STORE) and service.supervise(ended) == 0


def _private_install_keeps(folder: Path) -> bool:
    from hooks.lifecycle import timer

    machine = Mock(return_value="")
    made = ("hooks.lifecycle.timer.install_timer", "hooks.lifecycle.timer.remove_timer")
    made += ("hooks.lifecycle.reinstall.reconcile_units", "scripts.routing.login_schedule.reconcile")
    with (
        patch.object(timer, "real_home", return_value=folder),
        patch("scripts.host_guard.sync.reconcile", return_value=""),
        patch("scripts.lifecycle.html_service.install", return_value=""),
        patch(made[0], machine),
        patch(made[1], machine),
        patch(made[2], machine),
        patch(made[3], machine),
    ):
        timer.reconcile_units("python", "/probe", True)
        timer.reconcile_units("python", "/probe", False)
    return not machine.called


PARTS: tuple[Callable[[Path], bool], ...] = (_worktree_is_not_installed, _second_ends, _private_install_keeps)


def one_runs() -> bool:
    """Whether a worktree is told from the installed code, a second supervisor ends and a private install is harmless."""
    for part in PARTS:
        with TemporaryDirectory() as folder:
            if not part(Path(folder)):
                return False
    return True
