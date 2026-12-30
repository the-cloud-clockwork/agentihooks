"""One scheduler supervisor runs per store of a machine, whatever home folder it is started from."""

import os
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from scripts.scheduler import service
from scripts.scheduler.core import Scheduler

pytestmark = pytest.mark.unit

REPO = Path(__file__).resolve().parents[2]
SUPERVISOR = r"""
import os, sys
from pathlib import Path
from scripts.scheduler import service
service.real_home = lambda: Path(sys.argv[1])
RUNNER = "import os, sys, time\nwhile os.getppid() == int(sys.argv[1]): time.sleep(0.05)"
service._command = lambda mode: [sys.executable, "-c", RUNNER, str(os.getpid())]
sys.exit(service.main(["supervise"]))
"""
STORE = {
    "AGENTIHOOKS_DEPLOYMENT": "distributed",
    "AGENTIHOOKS_HIVE_ID": "one",
    "AGENTIHOOKS_SWARM_STORE": "records",
    "AGENTIHOOKS_BUS": "nats",
    "AGENTIHOOKS_BUS_URL": "nats://store.invalid:4222",
}
Start = Callable[..., "subprocess.Popen[str]"]


def _until(read: Callable[[], object], what: str) -> None:
    deadline = time.monotonic() + 40
    while not read():
        assert time.monotonic() < deadline, f"never seen: {what}"
        time.sleep(0.05)


def _serves(home: Path) -> bool:
    return any((home / ".cache" / "agentihooks" / "scheduler").rglob(service.RECORD))


@pytest.fixture
def start(tmp_path: Path) -> Iterator[Start]:
    """Start a real supervisor with a stand in runner from one home folder of the account in tmp_path."""
    begun: list[subprocess.Popen[str]] = []

    def begin(home: str, **settings: str) -> "subprocess.Popen[str]":
        folder = tmp_path / home
        folder.mkdir(exist_ok=True)
        environ = {"HOME": str(folder), "PATH": os.environ["PATH"], **STORE, **settings}
        begun.append(
            subprocess.Popen(
                [sys.executable, "-c", SUPERVISOR, str(tmp_path / "account")],
                cwd=REPO,
                env=environ,
                stderr=subprocess.PIPE,
                text=True,
            )
        )
        return begun[-1]

    (tmp_path / "account").mkdir()
    yield begin
    for process in begun:
        if process.poll() is None:
            process.terminate()
        process.communicate(timeout=20)


@pytest.mark.feature("scheduler-one-per-machine-store")
def test_a_supervisor_from_another_home_ends_while_a_live_one_holds_the_store(tmp_path: Path, start: Start) -> None:
    first = start("account")
    _until(lambda: _serves(tmp_path / "account"), "the first supervisor")
    second = start("private")
    _, said = second.communicate(timeout=30)
    assert second.returncode == 2, said
    assert "is already running" in said
    assert first.poll() is None
    assert not _serves(tmp_path / "private")


@pytest.mark.feature("scheduler-one-per-machine-store")
def test_the_place_of_a_killed_supervisor_is_taken_at_once_from_any_home(tmp_path: Path, start: Start) -> None:
    first = start("private")
    _until(lambda: _serves(tmp_path / "private"), "the first supervisor")
    first.kill()
    first.wait(timeout=10)
    second = start("account")
    _until(lambda: _serves(tmp_path / "account"), "the second supervisor")
    assert second.poll() is None


@pytest.mark.feature("scheduler-one-per-machine-store")
@pytest.mark.parametrize(
    "settings",
    [
        {"AGENTIHOOKS_BUS_URL": "nats://store.invalid:4333"},
        {"AGENTIHOOKS_HIVE_ID": "two"},
        {"AGENTIHOOKS_SWARM_KEY_PREFIX": "proof"},
        {"AGENTIHOOKS_STATE_BACKEND": "bus", "AGENTIHOOKS_BUS": "memory"},
    ],
    ids=["another server", "another member", "another prefix", "a store in memory"],
)
def test_the_supervisor_of_a_separate_store_runs_beside_it(
    tmp_path: Path, start: Start, settings: dict[str, str]
) -> None:
    first = start("account")
    _until(lambda: _serves(tmp_path / "account"), "the first supervisor")
    second = start("private", **settings)
    _until(lambda: _serves(tmp_path / "private"), "the supervisor of the separate store")
    assert (first.poll(), second.poll()) == (None, None)


@pytest.mark.feature("scheduler-one-per-machine-store")
def test_the_unit_takes_over_from_a_supervisor_of_another_home(tmp_path: Path, start: Start) -> None:
    outside = start("private")
    _until(lambda: _serves(tmp_path / "private"), "the supervisor started outside the unit")
    unit = start("account", **{service.UNIT_ENV: "1"})
    assert outside.wait(timeout=30) == 0
    _until(lambda: _serves(tmp_path / "account"), "the supervisor of the unit")
    assert unit.poll() is None


@pytest.fixture
def spawned(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Mock:
    """A caller in a private home of the account in tmp_path, whose spawned supervisors are only counted."""
    monkeypatch.setattr(service, "real_home", lambda: tmp_path / "account")
    monkeypatch.setattr(service.Path, "home", lambda: tmp_path / "caller")
    monkeypatch.setattr(service, "installed", lambda: True)
    spawn = Mock()
    monkeypatch.setattr(service, "subprocess", SimpleNamespace(Popen=spawn, DEVNULL=subprocess.DEVNULL))
    return spawn


@pytest.mark.feature("scheduler-one-per-machine-store")
def test_a_caller_starts_none_while_the_supervisor_of_another_home_lives(
    tmp_path: Path, start: Start, spawned: Mock
) -> None:
    first = start("account")
    _until(lambda: _serves(tmp_path / "account"), "the first supervisor")
    assert service.ensure_running(STORE) is False
    spawned.assert_not_called()
    assert service.ensure_running({**STORE, "AGENTIHOOKS_BUS_URL": "nats://store.invalid:4333"}) is True
    first.send_signal(signal.SIGKILL)
    first.wait(timeout=10)
    assert service.ensure_running(STORE) is True
    assert spawned.call_count == 2


@pytest.mark.feature("scheduler-one-per-machine-store")
def test_a_login_in_the_address_and_the_order_of_the_servers_name_the_same_store(
    tmp_path: Path, start: Start, spawned: Mock
) -> None:
    start("account", AGENTIHOOKS_BUS_URL="nats://a.invalid:4222,nats://b.invalid:4222")
    _until(lambda: _serves(tmp_path / "account"), "the first supervisor")
    given = "tls://made:up@b.invalid:4222,nats://a.invalid"
    assert service.ensure_running({**STORE, "AGENTIHOOKS_BUS_URL": given}) is False
    spawned.assert_not_called()


@pytest.mark.feature("scheduler-one-per-machine-store")
def test_the_unit_waits_once_for_a_supervisor_that_does_not_end(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    drain = Mock(return_value=False)
    monkeypatch.setenv(service.UNIT_ENV, "1")
    monkeypatch.setattr(service, "holder", lambda _environ: {"pid": 4242})
    monkeypatch.setattr(service, "_store_pid", lambda _environ: 4242)
    monkeypatch.setattr(service, "drain", drain)
    service._take_over(Event())
    assert drain.call_count == 1
    assert capsys.readouterr().err.count("still held its lock") == 1


@pytest.mark.feature("scheduler-one-per-machine-store")
def test_homes_of_a_local_deployment_keep_a_supervisor_each_as_they_keep_their_timers_apart(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The timers of a local deployment are keyed by the installation in the agentihooks home."""
    monkeypatch.setenv("AGENTIHOOKS_DEPLOYMENT", "local")
    locks: set[Path | None] = set()
    keys: set[str] = set()
    for home in (tmp_path / "one", tmp_path / "two"):
        home.mkdir()
        monkeypatch.setattr("hooks.config.AGENTIHOOKS_HOME", home)
        locks.add(service._store_file({**STORE, "AGENTIHOOKS_DEPLOYMENT": "local", "AGENTIHOOKS_HOME": str(home)}))
        keys.add(Scheduler(machine="proof").key("entries"))
    assert (len(locks), len(keys)) == (2, 2)


def _loaded_from(monkeypatch: pytest.MonkeyPatch, root: Path) -> None:
    """The code runs from root, which the package metadata does not name, as in every checkout on a hive."""
    root.mkdir(parents=True, exist_ok=True)
    monkeypatch.setattr(service, "ROOT", root)
    monkeypatch.setattr("scripts.install.AGENTIHOOKS_ROOT", root)


def _wheel(monkeypatch: pytest.MonkeyPatch, folder: Path) -> Path:
    """An agentihooks package installed from a wheel, first on the search path."""
    info = folder / "agentihooks-2.0.0.dist-info"
    info.mkdir(parents=True)
    (info / "METADATA").write_text("Metadata-Version: 2.1\nName: agentihooks\nVersion: 2.0.0\n")
    code = folder / "scripts" / "scheduler"
    code.mkdir(parents=True)
    (code / "service.py").write_text("")
    monkeypatch.syspath_prepend(str(folder))
    return folder


@pytest.mark.feature("scheduler-one-per-machine-store")
def test_a_copy_beside_an_installed_package_is_not_the_installed_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    package = _wheel(monkeypatch, tmp_path / "site-packages")
    _loaded_from(monkeypatch, tmp_path / "copy")
    assert service.installed() is False
    _loaded_from(monkeypatch, package)
    assert service.installed() is True


@pytest.mark.feature("scheduler-one-per-machine-store")
def test_package_metadata_inside_a_checkout_does_not_make_it_the_installed_code(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _loaded_from(monkeypatch, _wheel(monkeypatch, tmp_path / "checkout"))
    monkeypatch.setattr("scripts.install.install_root", lambda: tmp_path / "installed")
    assert service.installed() is False


@pytest.mark.feature("scheduler-one-per-machine-store")
def test_a_git_worktree_is_never_the_installed_code(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(service, "_package_folder", lambda: service.ROOT)
    _loaded_from(monkeypatch, tmp_path / "checkout")
    (tmp_path / "checkout" / ".git").mkdir()
    assert service.installed() is True
    _loaded_from(monkeypatch, tmp_path / "worktree")
    (tmp_path / "worktree" / ".git").write_text("gitdir: /made/up\n")
    assert service.installed() is False
