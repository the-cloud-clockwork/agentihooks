import json
import os
import signal
import socket
import subprocess
import sys
import time
from contextlib import nullcontext
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from scripts.swarm_ledger import ledger_link, server_lifetime

ROOT = Path(__file__).resolve().parents[2]
SERVER = ROOT / "scripts/swarm_ledger/ledger_server.py"
START_WAIT_S = 30


def start_command(folder: Path) -> Path:
    """The server's start command with the start wait of these tests, under the file name the run owner looks past."""
    folder.mkdir()
    command = folder / SERVER.name
    command.write_text(
        "from scripts.swarm_ledger import ledger_server\n"
        f"ledger_server.SERVER_WAIT = {START_WAIT_S}\n"
        "ledger_server.main()\n"
    )
    return command


def running(pid):
    try:
        return (Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]) not in {"Z", "X"}
    except OSError:
        return False


def test_running_reads_a_process_reaped_mid_read_as_gone(monkeypatch):
    def reaped(self, *args, **kwargs):
        raise ProcessLookupError(3, "No such process")

    monkeypatch.setattr(Path, "read_text", reaped)
    assert running(os.getpid()) is False


@pytest.mark.parametrize("state,alive", [("S", True), ("R", True), ("Z", False), ("X", False)])
def test_running_reads_a_zombie_or_a_process_being_reaped_as_gone(monkeypatch, state, alive):
    monkeypatch.setattr(Path, "read_text", lambda self, *args, **kwargs: f"7 (python) {state} 1 7 7")
    assert running(7) is alive


@pytest.mark.parametrize("ending", ["exit", "terminate", "kill"])
@pytest.mark.parametrize("explicit_owner", [True, False])
@pytest.mark.parametrize("mode", ["--ensure", "--serve"])
def test_detached_server_stops_when_its_run_ends(tmp_path, ending, explicit_owner, mode, ledger_port):
    from scripts.swarm_ledger import ledger_server

    port = ledger_port
    env = {
        **os.environ,
        "LEDGER_DIR": str(tmp_path),
        "LEDGER_PORT": str(port),
        "SWARM_RELOAD": "0",
        "PYTHONPATH": str(ROOT),
    }
    env.pop("LEDGER_RUN_PID", None)
    env.pop("LEDGER_RUN_START", None)
    script = (
        "import os, subprocess, sys, time\n"
        + ("os.environ['LEDGER_RUN_PID'] = str(os.getpid())\n" if explicit_owner else "")
        + "if sys.argv[3] == '--ensure': subprocess.run([sys.executable, sys.argv[1], sys.argv[3]], check=True)\n"
        + "else: subprocess.Popen([sys.executable, sys.argv[1], sys.argv[3]])\n"
        "while not os.path.exists(sys.argv[2]): time.sleep(0.01)\n"
    )
    command = start_command(tmp_path / "start") if mode == "--ensure" else SERVER
    run = subprocess.Popen([sys.executable, "-c", script, str(command), str(tmp_path / "end"), mode], env=env)
    pid = None
    try:
        deadline = time.monotonic() + START_WAIT_S
        while not ((tmp_path / ".server.pid").exists() and (tmp_path / ".server.pid").stat().st_size):
            assert run.poll() is None
            assert time.monotonic() < deadline
            time.sleep(0.01)
        pid = int((tmp_path / ".server.pid").read_text())
        assert running(pid)
        while ledger_link.serving(timeout=0.1, url=f"http://127.0.0.1:{port}") != str(tmp_path):
            assert run.poll() is None
            assert time.monotonic() < deadline
            time.sleep(0.01)
        if ending == "exit":
            (tmp_path / "end").touch()
        else:
            getattr(run, ending)()
        run.wait(timeout=5)
        deadline = time.monotonic() + ledger_server.DRAIN_S + 5
        while running(pid) and time.monotonic() < deadline:
            time.sleep(0.02)
        assert not running(pid), f"ledger server {pid} on port {port} survived its ended run"
    finally:
        if run.poll() is None:
            run.kill()
            run.wait(timeout=5)
        if pid and running(pid):
            try:
                os.kill(pid, signal.SIGTERM)
            except ProcessLookupError:
                pass


def test_detached_server_cleanup_accepts_a_process_reaped_after_the_running_check(tmp_path, monkeypatch, ledger_port):
    (tmp_path / ".server.pid").write_text("42")
    run = Mock()
    run.poll.return_value = 0
    monkeypatch.setattr(subprocess, "Popen", Mock(return_value=run))
    monkeypatch.setattr(ledger_link, "serving", lambda **kwargs: str(tmp_path))
    monkeypatch.setitem(globals(), "running", Mock(side_effect=[True, False, False, True]))
    kill = Mock(side_effect=ProcessLookupError(3, "No such process"))
    monkeypatch.setattr(os, "kill", kill)

    test_detached_server_stops_when_its_run_ends(tmp_path, "exit", True, "--ensure", ledger_port)

    kill.assert_called_once_with(42, signal.SIGTERM)


def pause_publication(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, before: int = 0, after: int = 0) -> None:
    startup = tmp_path / "startup"
    startup.mkdir()
    (startup / "sitecustomize.py").write_text(
        "import time\n"
        "from pathlib import Path\n"
        "write_text = Path.write_text\n"
        "def publish(self, *args, **kwargs):\n"
        "    published = self.name == '.server.pid'\n"
        f"    time.sleep({before} if published else 0)\n"
        "    result = write_text(self, *args, **kwargs)\n"
        "    if published:\n"
        "        write_text(self.parent / 'startup-paused', 'yes')\n"
        f"        time.sleep({after})\n"
        "    return result\n"
        "Path.write_text = publish\n"
    )
    popen = subprocess.Popen

    def start(*args: Any, **kwargs: Any) -> Any:
        kwargs["env"]["PYTHONPATH"] = os.pathsep.join((str(startup), kwargs["env"]["PYTHONPATH"]))
        return popen(*args, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", start)


def test_detached_server_stop_deadline_excludes_startup_after_pid_publication(tmp_path, monkeypatch, ledger_port):
    pause_publication(tmp_path, monkeypatch, after=4)
    test_detached_server_stops_when_its_run_ends(tmp_path, "kill", True, "--serve", ledger_port)
    assert (tmp_path / "startup-paused").read_text() == "yes"


@pytest.mark.parametrize("mode", ["--ensure", "--serve"])
def test_detached_server_end_is_checked_after_a_start_slowed_by_a_loaded_runner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mode: str, ledger_port: int
) -> None:
    pause_publication(tmp_path, monkeypatch, before=11)
    test_detached_server_stops_when_its_run_ends(tmp_path, "terminate", False, mode, ledger_port)
    assert (tmp_path / "startup-paused").read_text() == "yes"


@pytest.mark.wall_clock
def test_detached_server_stop_deadline_covers_a_request_held_through_the_drain_bound(
    tmp_path, monkeypatch, ledger_port
):
    held, held_at = [], []
    serving = ledger_link.serving

    def hold(**kwargs):
        found = serving(**kwargs)
        if found == str(tmp_path) and not held:
            held.append(socket.create_connection(("127.0.0.1", ledger_port)))
            held[0].sendall(b"GET / HTTP/1.1\r\n")
            held_at.append(time.monotonic())
        return found

    monkeypatch.setattr(ledger_link, "serving", hold)
    try:
        test_detached_server_stops_when_its_run_ends(tmp_path, "exit", True, "--ensure", ledger_port)
        stopped = time.monotonic()
    finally:
        for connection in held:
            connection.close()
    from scripts.swarm_ledger import ledger_server

    assert stopped - held_at[0] >= ledger_server.DRAIN_S


def fake_process(proc, pid=7, ppid=1, start=99, state="S", comm="python", argv=(b"python",)):
    root = proc / str(pid)
    root.mkdir(parents=True, exist_ok=True)
    fields = [state, str(ppid), "7", "7", *["0"] * 15, str(start)]
    (root / "stat").write_text(f"{pid} ({comm}) " + " ".join(fields))
    (root / "cmdline").write_bytes(b"\0".join(argv))
    return root


def test_process_identity_reads_start_time_and_parent_even_with_spaces_in_the_name(tmp_path):
    fake_process(tmp_path, comm="a (name)", argv=(b"python", b"-m", b"pytest"))
    assert server_lifetime.process(7, tmp_path) == {
        "pid": 7,
        "ppid": 1,
        "start": 99,
        "state": "S",
        "argv": [b"python", b"-m", b"pytest"],
    }


@pytest.mark.parametrize("stat", ["missing", "bad", "7 (python) S nope"])
def test_unreadable_process_is_gone(tmp_path, stat):
    root = tmp_path / "7"
    root.mkdir()
    if stat != "missing":
        (root / "stat").write_text(stat)
    assert server_lifetime.process(7, tmp_path) is None


@pytest.mark.parametrize("state,start,expected", [("S", 99, False), ("Z", 99, True), ("X", 99, True), ("S", 100, True)])
def test_owner_identity_rejects_zombies_and_reused_pids(tmp_path, state, start, expected):
    fake_process(tmp_path, start=start, state=state)
    assert server_lifetime.ended((7, 99), tmp_path) is expected
    assert server_lifetime.ended((8, 99), tmp_path) is True


@pytest.mark.parametrize(
    "configured,expected",
    [
        ({"LEDGER_RUN_PID": "7"}, (7, 99)),
        ({"LEDGER_RUN_PID": "7", "LEDGER_RUN_START": "98"}, (7, 98)),
        ({"LEDGER_RUN_PID": "8"}, (8, 0)),
    ],
)
def test_explicit_owner_keeps_its_original_start_identity(tmp_path, configured, expected):
    fake_process(tmp_path)
    assert server_lifetime.owner(configured, tmp_path) == expected


@pytest.mark.parametrize(
    "comm,argv",
    [
        ("python", (b"python", b"-m", b"pytest")),
        ("python", (b"python", b"-m", b"mutmut")),
        ("bash", (b"bash",)),
        ("sh", (b"sh",)),
        ("zsh", (b"zsh",)),
        ("fish", (b"fish",)),
        ("codex", (b"codex",)),
        ("claude", (b"claude",)),
    ],
)
def test_owner_follows_client_processes_to_the_run(tmp_path, monkeypatch, comm, argv):
    fake_process(tmp_path, pid=9, ppid=7, start=101, argv=(b"python", b"ledger.py"))
    fake_process(tmp_path, comm=comm, argv=argv)
    monkeypatch.setattr(server_lifetime.os, "getppid", lambda: 9)
    assert server_lifetime.owner({}, tmp_path) == (7, 99)


@pytest.mark.parametrize("pid,expected", [(7, (7, 99)), (2, (2, 99)), (1, None), (8, None)])
def test_owner_without_a_known_runner_uses_the_live_parent(tmp_path, monkeypatch, pid, expected):
    fake_process(tmp_path)
    fake_process(tmp_path, pid=2)
    fake_process(tmp_path, pid=1)
    monkeypatch.setattr(server_lifetime.os, "getppid", lambda: pid)
    assert server_lifetime.owner({}, tmp_path) == expected


@pytest.mark.parametrize(
    "folder,port,expected",
    [
        ("development-ledger", 8765, True),
        ("development-ledger", 9999, False),
        ("scratch", 8765, False),
        ("scratch", 9999, False),
    ],
)
def test_only_the_shared_folder_and_port_are_exempt(tmp_path, monkeypatch, folder, port, expected):
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    assert server_lifetime.shared(tmp_path / folder, port) is expected


@pytest.mark.parametrize(
    "folder,port,expected",
    [
        ("relocated", 9911, True),
        ("relocated", 8765, False),
        ("development-ledger", 9911, False),
        ("scratch", 9911, False),
    ],
)
def test_shared_exemption_follows_the_link_folder_and_default_port(tmp_path, monkeypatch, folder, port, expected):
    monkeypatch.setenv("LEDGER_DIR", str(tmp_path / "scratch"))
    monkeypatch.setenv("LEDGER_PORT", "9999")
    monkeypatch.setattr(
        ledger_link,
        "shared_directory",
        lambda environ: Path(environ.get("LEDGER_DIR", "")).resolve() == (tmp_path / "relocated").resolve(),
    )
    monkeypatch.setattr(ledger_link, "address", lambda environ: ("127.0.0.1", int(environ.get("LEDGER_PORT", "9911"))))
    assert server_lifetime.shared(tmp_path / folder, port) is expected


def test_launch_environment_preserves_settings_and_pins_the_owner(tmp_path, monkeypatch):
    monkeypatch.setattr(server_lifetime, "os", SimpleNamespace(environ={"SWARM_RELOAD": "0", "OTHER": "keep"}))
    owner = Mock(return_value=(7, 99))
    monkeypatch.setattr(server_lifetime, "owner", owner)
    assert server_lifetime.environment(tmp_path, 9999) == {
        "SWARM_RELOAD": "0",
        "OTHER": "keep",
        "LEDGER_RUN_PID": "7",
        "LEDGER_RUN_START": "99",
    }
    owner.assert_called_once_with(
        {
            "SWARM_RELOAD": "0",
            "OTHER": "keep",
            "LEDGER_RUN_PID": "7",
            "LEDGER_RUN_START": "99",
        }
    )


def test_shared_launch_discards_test_owner_markers(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setattr(
        server_lifetime,
        "os",
        SimpleNamespace(environ={"LEDGER_RUN_PID": "7", "LEDGER_RUN_START": "99", "OTHER": "keep"}),
    )
    assert server_lifetime.environment(tmp_path / "development-ledger", 8765) == {"OTHER": "keep"}


def test_launch_without_an_owner_preserves_the_environment(tmp_path, monkeypatch):
    monkeypatch.setattr(server_lifetime, "os", SimpleNamespace(environ={"OTHER": "keep"}))
    monkeypatch.setattr(server_lifetime, "owner", lambda env: None)
    assert server_lifetime.environment(tmp_path, 9999) == {"OTHER": "keep"}


@pytest.mark.parametrize("ending", ["owner", "folder", "cwd", "stopped"])
def test_watch_stops_on_run_or_folder_end_and_cancels_on_server_exit(tmp_path, monkeypatch, ending):
    folder = tmp_path / "ledger"
    folder.mkdir()
    env = {"LEDGER_RUN_PID": "7", "LEDGER_RUN_START": "99"}
    environment = Mock(return_value=env)
    owner = Mock(return_value=(7, 99))
    ended = Mock(return_value=ending == "owner")
    monkeypatch.setattr(server_lifetime, "environment", environment)
    monkeypatch.setattr(server_lifetime, "owner", owner)
    monkeypatch.setattr(server_lifetime, "ended", ended)
    monkeypatch.setattr(server_lifetime, "os", SimpleNamespace(environ={}))
    thread = Mock()
    monkeypatch.setattr(server_lifetime.threading, "Thread", thread)
    cwd = tmp_path / "cwd"
    cwd.mkdir()
    monkeypatch.setattr(Path, "cwd", classmethod(lambda cls: cwd))
    httpd = Mock()
    stopped = server_lifetime.watch(httpd, folder, 9999)
    environment.assert_called_once_with(folder, 9999)
    owner.assert_called_once_with(env)
    stopped.wait = Mock(side_effect=[ending == "stopped", AssertionError("watch ignored run end")])
    assert json.loads((folder / ".server.owner.json").read_text()) == {"pid": 7, "start": 99}
    assert server_lifetime.os.environ == {"LEDGER_RUN_PID": "7", "LEDGER_RUN_START": "99"}
    thread.return_value.start.assert_called_once_with()
    assert thread.call_args.kwargs["daemon"] is True
    if ending == "folder":
        (folder / ".server.owner.json").unlink()
        folder.rmdir()
    elif ending == "cwd":
        cwd.rmdir()
    elif ending == "stopped":
        stopped.set()
    thread.call_args.kwargs["target"]()
    assert httpd.shutdown.call_count == (0 if ending == "stopped" else 1)
    ended.assert_called_once_with((7, 99))
    if ending == "stopped":
        stopped.wait.assert_called_once_with(0.25)
    else:
        stopped.wait.assert_not_called()


@pytest.mark.parametrize("kind", ["shared", "unowned"])
def test_watch_does_not_start_for_the_shared_service_or_an_unowned_foreground_service(tmp_path, monkeypatch, kind):
    monkeypatch.setattr(server_lifetime, "shared", lambda folder, port: kind == "shared")
    monkeypatch.setattr(server_lifetime, "owner", lambda env: None)
    thread = Mock()
    monkeypatch.setattr(server_lifetime.threading, "Thread", thread)
    stopped = server_lifetime.watch(Mock(), tmp_path, 8765)
    assert not stopped.is_set()
    thread.assert_not_called()


def test_server_closes_its_socket_and_cancels_the_watch_on_exit(tmp_path, monkeypatch):
    from scripts.swarm_ledger import ledger_server

    monkeypatch.setattr(ledger_server.core, "LEDGER_DIR", tmp_path)
    monkeypatch.setattr(ledger_server, "PIDFILE", tmp_path / ".server.pid")
    monkeypatch.setattr(ledger_server.threading, "Thread", Mock())
    monkeypatch.setattr("scripts.swarm_ledger.outbox_host.running", lambda repository: nullcontext())
    httpd = Mock()
    factory = Mock(return_value=httpd)
    monkeypatch.setattr(ledger_server, "ThreadingHTTPServer", factory)
    stopped = Mock()
    watch = Mock(return_value=stopped)
    monkeypatch.setattr(server_lifetime, "watch", watch)
    ledger_server.serve()
    factory.assert_called_once_with(
        (ledger_server.HOST, ledger_server.PORT), ledger_server.Handler, bind_and_activate=False
    )
    watch.assert_called_once_with(httpd, tmp_path, ledger_server.PORT)
    assert (tmp_path / ".server.pid").read_text() == str(os.getpid())
    httpd.serve_forever.assert_called_once_with(ledger_server.POLL_S)
    stopped.set.assert_called_once_with()
    httpd.server_close.assert_called_once_with()


def test_hook_pins_the_run_before_detaching_the_ensure_process(tmp_path, monkeypatch):
    import ledger_link

    from scripts.swarm_ledger import ledger_hook

    (tmp_path / "sample.json").write_text("{}")
    monkeypatch.setenv("LEDGER_AUTOSTART", "1")
    monkeypatch.setattr(ledger_hook, "LEDGER_DIR", tmp_path)
    monkeypatch.setattr(ledger_link, "address", lambda: ("127.0.0.1", 9999))
    monkeypatch.setattr(ledger_hook.socket, "create_connection", Mock(side_effect=OSError))
    env = {"LEDGER_RUN_PID": "7", "LEDGER_RUN_START": "99"}
    environment = Mock(return_value=env)
    monkeypatch.setattr(server_lifetime, "environment", environment)
    start = Mock()
    monkeypatch.setattr(ledger_hook.subprocess, "Popen", start)
    ledger_hook.serve_ledgers()
    environment.assert_called_once_with(tmp_path, 9999)
    assert start.call_args.kwargs["env"] == env
    assert start.call_args.kwargs["start_new_session"] is True
    assert start.call_args.args[0][-1] == "--ensure"


@pytest.mark.parametrize(
    "argv",
    [
        (b"agentihooks", b"ledger", b"serve"),
        (b"python", b"/code/ledger_hook.py"),
        (b"python", b"/code/ledger_server.py"),
        (b"python", b"-m", b"hooks", b"extra"),
        (b"python", b"-m", b"scripts.install", b"extra"),
        (b"python", b"-m", b"scripts.entry", b"extra"),
    ],
)
def test_each_launcher_keeps_the_original_run_owner(tmp_path, monkeypatch, argv):
    fake_process(tmp_path, pid=9, ppid=7, start=101, argv=argv)
    fake_process(tmp_path, argv=(b"python", b"proof.py"))
    monkeypatch.setattr(server_lifetime.os, "getppid", lambda: 9)
    assert server_lifetime.owner({}, tmp_path) == (7, 99)


def test_a_proof_argument_named_after_a_launcher_does_not_change_ownership(tmp_path, monkeypatch):
    fake_process(tmp_path, pid=9, ppid=7, start=101, argv=(b"python", b"proof.py", b"ledger.py"))
    fake_process(tmp_path)
    monkeypatch.setattr(server_lifetime.os, "getppid", lambda: 9)
    assert server_lifetime.owner({}, tmp_path) == (9, 101)


def test_shared_launch_without_owner_markers_needs_no_cleanup(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setattr(server_lifetime, "os", SimpleNamespace(environ={}))
    assert server_lifetime.environment(tmp_path / "development-ledger", 8765) == {}


def test_shared_watch_uses_the_actual_address_and_starts_no_thread(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    thread = Mock()
    monkeypatch.setattr(server_lifetime.threading, "Thread", thread)
    stopped = server_lifetime.watch(Mock(), tmp_path / "development-ledger", 8765)
    assert not stopped.is_set()
    thread.assert_not_called()


def test_ensure_passes_its_effective_folder_and_port_to_the_lifetime_owner(tmp_path, monkeypatch):
    from scripts.swarm_ledger import ledger_server

    monkeypatch.setattr(ledger_server.core, "LEDGER_DIR", tmp_path)
    monkeypatch.setattr(ledger_server, "LOGFILE", tmp_path / ".server.log")
    monkeypatch.setattr(ledger_server.ledger_link, "serving", Mock(side_effect=[None, str(tmp_path)]))
    monkeypatch.setattr(ledger_server, "port_held", lambda: False)
    monkeypatch.setattr(ledger_server, "server_process_alive", lambda: False)
    monkeypatch.setattr(ledger_server.subprocess, "Popen", Mock())
    environment = Mock(return_value={"LEDGER_RUN_PID": "7", "LEDGER_RUN_START": "99"})
    monkeypatch.setattr(server_lifetime, "environment", environment)
    ledger_server.ensure()
    environment.assert_called_once_with(tmp_path, ledger_server.PORT)
    assert ledger_server.subprocess.Popen.call_args.kwargs["env"]["LEDGER_RUN_PID"] == "7"
    assert ledger_server.subprocess.Popen.call_args.kwargs["env"]["LEDGER_RUN_START"] == "99"
