"""The timer service follows the build of an installed package as it follows the commit of a checkout."""

import json
import os
import shutil
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from scripts.scheduler import service

pytestmark = pytest.mark.unit

OLD, NEW = "a" * 40, "b" * 40
REPO = Path(__file__).resolve().parents[2]


def _package(root: Path, commit: str = "", version: str = "2.0.0", whole: bool = True) -> Path:
    info = root / f"agentihooks-{version}.dist-info"
    info.mkdir(parents=True)
    if commit:
        url = {"url": "https://example.invalid/agentihooks", "vcs_info": {"vcs": "git", "commit_id": commit}}
        (info / "direct_url.json").write_text(json.dumps(url))
    if whole:
        (info / "INSTALLER").write_text("uv\n")
    return info


@pytest.fixture
def packages(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """The site-packages folder this service was loaded from, with the old build in it."""
    root = tmp_path / "site-packages"
    _package(root, OLD, "1.0.0")
    monkeypatch.setattr(service, "ROOT", root)
    monkeypatch.setattr(service, "runtime_dir", lambda *_args: tmp_path)
    return root


def _update(root: Path) -> None:
    shutil.rmtree(root / "agentihooks-1.0.0.dist-info")
    _package(root, NEW)


def _recorded(folder: Path) -> str:
    return json.loads((folder / service.RECORD).read_text())["revision"]


@pytest.mark.parametrize("folder", ["site-packages", "dist-packages"])
@pytest.mark.feature("scheduler-runner-reload-on-package-build")
def test_a_package_names_its_commit_or_its_version_once_its_installer_is_done(tmp_path: Path, folder: str) -> None:
    root = tmp_path / folder
    root.mkdir()
    assert service.build(root) == ""
    info = _package(root, OLD, whole=False)
    assert service.build(root) == ""
    (info / "INSTALLER").write_text("uv\n")
    assert service.build(root) == OLD
    (info / "direct_url.json").write_text("{")
    assert service.build(root) == ""
    (info / "direct_url.json").write_text(json.dumps({"url": "file:///wheel", "archive_info": {}}))
    assert service.build(root) == "2.0.0"
    (info / "direct_url.json").unlink()
    assert service.build(root) == "2.0.0"
    _package(root, NEW, "3.0.0")
    assert service.build(root) == ""


@pytest.mark.feature("scheduler-runner-reload-on-package-build")
def test_a_package_inside_a_checkout_never_names_the_commit_of_that_checkout(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setattr(service, "revision", lambda root: f"commit of {root}")
    assert service.build(tmp_path) == f"commit of {tmp_path}"
    assert service.build(tmp_path / "site-packages") == ""


def _runner(pid: int, ended: bool = False) -> Mock:
    child = Mock(pid=pid, returncode=1)
    child.poll.side_effect = lambda: 1 if ended or child.terminate.called else None
    return child


def _supervised(
    monkeypatch: pytest.MonkeyPatch,
    children: Sequence[Mock],
    second: Callable[[int], bool],
    answer: Callable[[int], int],
) -> tuple[Mock, list[list[str]]]:
    """Run the supervisor over fake runners: second(n) acts in its n-th wait and says stop, answer(n) is the n-th probe."""
    probes: list[list[str]] = []
    waits: list[float] = []

    def probe(argv: list[str], **_kwargs: object) -> SimpleNamespace:
        probes.append(argv)
        return SimpleNamespace(returncode=answer(len(probes)))

    def wait(seconds: float) -> bool:
        waits.append(seconds)
        return second(len(waits))

    spawn = Mock(side_effect=children)
    faked = SimpleNamespace(
        Popen=spawn, run=probe, DEVNULL=subprocess.DEVNULL, SubprocessError=subprocess.SubprocessError
    )
    monkeypatch.setattr(service, "subprocess", faked)
    monkeypatch.setattr(service, "time", SimpleNamespace(monotonic=lambda: 100.0 * len(waits), time=time.time))
    stop = Mock(spec=Event)
    stop.is_set.return_value = False
    stop.wait.side_effect = wait
    assert service.supervise(stop) == 0
    return spawn, probes


@pytest.mark.feature("scheduler-runner-reload-on-package-build")
def test_a_supervisor_starts_its_runner_from_a_new_package_build_and_names_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, packages: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    old, new = _runner(11), _runner(12)

    def second(number: int) -> bool:
        if number == 1:
            assert _recorded(tmp_path) == OLD
            shutil.rmtree(packages / "agentihooks-1.0.0.dist-info")
        if number == 2:
            old.terminate.assert_not_called()
            _package(packages, NEW)
        return number == 5

    spawn, probes = _supervised(monkeypatch, [old, new], second, lambda number: 0)
    assert spawn.call_count == 2
    old.terminate.assert_called_once_with()
    old.wait.assert_called_once_with()
    assert probes == [[sys.executable, "-m", "scripts.scheduler.service", "probe"]]
    assert _recorded(tmp_path) == NEW
    assert capsys.readouterr().err.splitlines()[0] == (
        f"the scheduler supervisor {os.getpid()} restarts its runner 11: the package moved from {OLD} to {NEW}"
    )


@pytest.mark.feature("scheduler-runner-reload-on-package-build")
def test_a_new_package_build_that_does_not_answer_yet_leaves_the_old_runner_at_work(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, packages: Path
) -> None:
    old = _runner(11)
    asked: list[int] = []

    def answer(number: int) -> int:
        old.terminate.assert_not_called()
        asked.append(number)
        if number == 2:
            shutil.rmtree(packages / "agentihooks-2.0.0.dist-info")
            _package(packages, NEW, "3.0.0", whole=False)
        return 1 if number == 1 else 0

    def second(number: int) -> bool:
        if number == 1:
            _update(packages)
        if number == 4:
            assert asked == [1, 2]
            (packages / "agentihooks-3.0.0.dist-info" / "INSTALLER").write_text("uv\n")
        return number == 7

    spawn, _probes = _supervised(monkeypatch, [old, _runner(12)], second, answer)
    assert asked == [1, 2, 3]
    assert spawn.call_count == 2
    assert _recorded(tmp_path) == NEW


@pytest.mark.feature("scheduler-runner-reload-on-package-build")
def test_a_new_build_whose_store_refuses_the_credential_still_replaces_the_runner(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, packages: Path
) -> None:
    def second(number: int) -> bool:
        if number == 1:
            _update(packages)
        return number == 4

    spawn, _probes = _supervised(monkeypatch, [_runner(11), _runner(12)], second, lambda number: service.REFUSED)
    assert spawn.call_count == 2
    assert _recorded(tmp_path) == NEW


@pytest.mark.feature("scheduler-runner-reload-on-package-build")
def test_a_runner_that_ends_while_its_package_is_replaced_starts_again_only_from_the_whole_new_one(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, packages: Path
) -> None:
    new = _runner(12)

    def second(number: int) -> bool:
        if number == 1:
            shutil.rmtree(packages / "agentihooks-1.0.0.dist-info")
        if number == 3:
            new.poll.assert_not_called()
            _package(packages, NEW)
        return number == 6

    spawn, _probes = _supervised(monkeypatch, [_runner(11, ended=True), new], second, lambda number: 0)
    assert spawn.call_count == 2
    assert _recorded(tmp_path) == NEW


@pytest.mark.feature("scheduler-runner-reload-on-package-build")
def test_a_supervisor_whose_package_never_comes_back_ends_and_frees_its_lock(
    monkeypatch: pytest.MonkeyPatch, packages: Path
) -> None:
    def second(number: int) -> bool:
        if number == 1:
            shutil.rmtree(packages)
        assert number < 10
        return False

    with pytest.raises(service.PackageGone, match="did not come back within 300 seconds"):
        _supervised(monkeypatch, [_runner(11, ended=True)], second, lambda number: 0)
    with service.machine_lock("supervisor"):
        pass


def _held(monkeypatch: pytest.MonkeyPatch, record: dict[str, object]) -> Mock:
    spawn = Mock()
    monkeypatch.setattr(service, "holder", lambda _environ: record)
    monkeypatch.setattr(service, "installed", lambda: True)
    monkeypatch.setattr(service, "subprocess", SimpleNamespace(Popen=spawn, DEVNULL=subprocess.DEVNULL))
    monkeypatch.setenv("AGENTIHOOKS_STATE_BACKEND", "bus")
    return spawn


@pytest.mark.parametrize(
    ("changed", "replaced"),
    [({}, True), ({"revision": OLD}, False), ({"root": "/another/site-packages"}, False)],
)
@pytest.mark.feature("scheduler-runner-reload-on-package-build")
def test_a_caller_replaces_only_a_supervisor_of_its_own_package_that_names_no_build(
    monkeypatch: pytest.MonkeyPatch, packages: Path, changed: dict[str, object], replaced: bool
) -> None:
    spawn = _held(monkeypatch, {"pid": 4242, "root": str(packages), "revision": "", **changed})
    with service.machine_lock("supervisor"):
        assert service.ensure_running() is replaced
        assert spawn.call_count == int(replaced)
        with service.machine_lock("successor"):
            assert service.ensure_running() is False
    assert spawn.call_count == int(replaced)


@pytest.mark.feature("scheduler-runner-reload-on-package-build")
def test_a_caller_leaves_a_supervisor_that_names_no_build_while_the_package_is_half_replaced(
    monkeypatch: pytest.MonkeyPatch, packages: Path
) -> None:
    (packages / "agentihooks-1.0.0.dist-info" / "INSTALLER").unlink()
    spawn = _held(monkeypatch, {"pid": 4242, "root": str(packages), "revision": ""})
    with service.machine_lock("supervisor"):
        assert service.ensure_running() is False
    spawn.assert_not_called()


@pytest.mark.feature("scheduler-runner-reload-on-package-build")
def test_a_successor_waits_until_the_pass_of_the_old_supervisor_is_over(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, packages: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _held(monkeypatch, {"pid": 4242, "root": str(packages), "revision": ""})
    drained: list[int] = []

    def drain(pid: int, _environ: object) -> bool:
        with pytest.raises(service.AlreadyRunning), service.machine_lock("successor"):
            pass
        drained.append(pid)
        return len(drained) == 3

    monkeypatch.setattr(service, "drain", drain)
    stop = Mock(spec=Event)
    stop.is_set.side_effect = [False, False, True]
    assert service.supervise(stop) == 0
    assert drained == [4242, 4242, 4242]
    assert _recorded(tmp_path) == OLD
    assert capsys.readouterr().err.splitlines()[0] == (
        f"the scheduler supervisor {os.getpid()} takes over from supervisor 4242, which names no build"
    )


@pytest.mark.feature("scheduler-runner-reload-on-package-build")
def test_a_successor_told_to_stop_waits_no_longer(monkeypatch: pytest.MonkeyPatch, packages: Path) -> None:
    _held(monkeypatch, {"pid": 4242, "root": str(packages), "revision": ""})
    drain = Mock(return_value=False)
    monkeypatch.setattr(service, "drain", drain)
    stop = Event()
    stop.set()
    assert service.supervise(stop) == 0
    drain.assert_called_once()


@pytest.mark.feature("scheduler-runner-reload-on-package-build")
def test_a_successor_ends_when_another_supervisor_took_the_place_of_the_old_one(
    monkeypatch: pytest.MonkeyPatch, packages: Path
) -> None:
    held: dict[str, object] = {"pid": 4242, "root": str(packages), "revision": ""}
    _held(monkeypatch, held)

    def drain(_pid: int, _environ: object) -> bool:
        assert held["pid"] == 4242
        held.update(pid=4343, revision=OLD)
        return False

    monkeypatch.setattr(service, "drain", drain)
    with service.machine_lock("supervisor"), pytest.raises(service.AlreadyRunning):
        service.supervise(Event())


OLD_SERVICE = """
import json, os, signal, sys, time
from scripts.scheduler import service
ended = []
signal.signal(signal.SIGTERM, lambda *_: ended.append(1))
with service.machine_lock("supervisor"):
    record = {"pid": os.getpid(), "root": sys.argv[1], "revision": "", "started": time.time()}
    (service.runtime_dir() / service.RECORD).write_text(json.dumps(record))
    print("held", flush=True)
    while not ended:
        time.sleep(0.05)
"""
CALLER = """
from scripts.scheduler import service
service.installed = lambda: True
print(service.ensure_running())
"""


def _until(read: Callable[[], object], what: str) -> None:
    deadline = time.monotonic() + 40
    while not read():
        assert time.monotonic() < deadline, f"never seen: {what}"
        time.sleep(0.1)


def _alive(pid: int) -> bool:
    try:
        return Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0] != "Z"
    except FileNotFoundError:
        return False


@pytest.mark.feature("scheduler-runner-reload-on-package-build")
def test_an_installed_service_takes_over_from_an_old_one_and_follows_the_next_update(tmp_path: Path) -> None:
    """The real processes from a real site-packages folder: the installed service replaces one that names no build, and
    an update moves only its runner, once the update is whole."""
    root = tmp_path / "site-packages"
    for folder in ("scripts", "hooks"):
        shutil.copytree(REPO / folder, root / folder, ignore=shutil.ignore_patterns("__pycache__", "node_modules"))
    _package(root, OLD, "1.0.0")
    environ = {
        "HOME": str(tmp_path),
        "PATH": os.environ["PATH"],
        "AGENTIHOOKS_HOME": str(tmp_path / ".agentihooks"),
        "AGENTIHOOKS_STATE_BACKEND": "bus",
        "AGENTIHOOKS_BUS": "memory",
    }

    def python(*argv: str) -> "subprocess.Popen[str]":
        return subprocess.Popen(
            [sys.executable, *argv], cwd=root, env=environ, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True
        )

    def record() -> dict[str, object]:
        try:
            return json.loads((folder / service.RECORD).read_text())
        except ValueError:
            return {}

    def runner() -> int:
        lock = folder / "runner.lock"
        return int(lock.read_text() or 0) if lock.exists() else 0

    supervisor = 0
    before = python("-c", OLD_SERVICE, str(root))
    try:
        assert before.stdout is not None and before.stdout.readline() == "held\n"
        folder = next((tmp_path / ".cache" / "agentihooks" / "scheduler").glob("*/supervisor.json")).parent
        said, trouble = python("-c", CALLER).communicate(timeout=60)
        assert said == "True\n", trouble
        _until(lambda: record().get("revision") == OLD, "the installed service names its build")
        assert before.wait(timeout=10) == 0
        supervisor = int(str(record()["pid"]))
        _until(runner, "a runner of the old build")
        first = runner()

        shutil.rmtree(root / "agentihooks-1.0.0.dist-info")
        half = _package(root, NEW, whole=False)
        time.sleep(3)
        assert _alive(first) and runner() == first, (folder / "scheduler.log").read_text()
        assert record()["revision"] == OLD
        (half / "INSTALLER").write_text("uv\n")
        _until(lambda: record().get("revision") == NEW, "the service names the new build")
        assert record()["pid"] == supervisor
        _until(lambda: runner() not in (0, first) and _alive(runner()), "a runner of the new build")
        assert not _alive(first)
    finally:
        if before.poll() is None:
            before.kill()
        if supervisor:
            os.kill(supervisor, signal.SIGTERM)
    _until(lambda: not _alive(supervisor), "the end of the service")
