import functools
import http.server
import importlib
import inspect
import json
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import pytest
import yaml

from scripts.swarm import stack_init
from scripts.swarm_ledger import api_service, server_compose
from scripts.swarm_ledger import ledger_server as server

ROOT = Path(__file__).resolve().parents[2]
HIVE_LISTING = ("ps", "--status", "running", "--services", "hive")


def test_the_compose_file_is_the_one_beside_the_code():
    assert server_compose.COMPOSE_FILE == server_compose.primary(ROOT) / "deploy" / "compose" / "ledger.yaml"
    assert server_compose.ROOT == server_compose.primary(ROOT)
    assert server_compose.SERVICE == "ledger"


def test_a_worktree_resolves_to_its_primary_checkout(tmp_path):
    primary = tmp_path / "repo"
    worktree = tmp_path / "worktrees" / "repo" / "eng-1"
    worktree.mkdir(parents=True)
    (worktree / ".git").write_text(f"gitdir: {primary}/.git/worktrees/eng-1\n")
    assert server_compose.primary(worktree) == primary.resolve()
    (primary / ".git").mkdir(parents=True)
    assert server_compose.primary(primary) == primary
    assert server_compose.primary(tmp_path / "installed") == tmp_path / "installed"
    (worktree / ".git").write_text("gitdir: ../../../repo/.git/worktrees/eng-1\n")
    assert server_compose.primary(worktree) == primary.resolve()


def shared(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path))
    folder = tmp_path / "development-ledger"
    folder.mkdir()
    return folder


def test_only_the_shared_folder_with_docker_and_the_compose_file_uses_compose(tmp_path, monkeypatch):
    folder = shared(tmp_path, monkeypatch)
    docker = {"docker": "/usr/bin/docker"}.get
    present = tmp_path / "ledger.yaml"
    present.touch()
    assert server_compose.used(folder, {}, docker, present)
    assert not server_compose.used(tmp_path / "scratch", {}, docker, present)
    assert not server_compose.used(folder, {}, {}.get, present)
    assert not server_compose.used(folder, {}, docker, tmp_path / "gone.yaml")
    assert not server_compose.used(folder, {"LEDGER_SERVER_RUNTIME": "process"}, docker, present)
    assert server_compose.used(folder, {"LEDGER_SERVER_RUNTIME": "compose"}, docker, present)


def adopt(tmp_path, folder):
    stack = tmp_path / ".agentihooks" / "swarm-stack"
    stack.mkdir(parents=True)
    (stack / ".env").write_text(f"SWARM_PORT=8765\nSWARM_ADOPT_LEDGER_DIR={folder}\n")
    return stack


def test_an_adopted_folder_uses_the_bundle_even_without_docker_or_the_legacy_file(tmp_path, monkeypatch):
    folder = shared(tmp_path, monkeypatch)
    gone = tmp_path / "gone.yaml"
    assert not server_compose.adopted(folder, {})
    assert not server_compose.used(folder, {}, {}.get, gone)
    adopt(tmp_path, folder)
    assert server_compose.adopted(folder, {})
    assert not server_compose.adopted(tmp_path / "scratch", {})
    assert server_compose.used(folder, {}, {}.get, gone)
    assert not server_compose.used(folder, {"LEDGER_SERVER_RUNTIME": "process"}, {}.get, gone)
    elsewhere = tmp_path / "elsewhere"
    assert not server_compose.adopted(folder, {"AGENTIHOOKS_HOME": str(elsewhere)})


@pytest.mark.feature("compose-ledger-start-pulls-image")
def test_adoption_sends_start_and_stop_to_the_bundle_swarm_service(tmp_path, monkeypatch):
    folder = shared(tmp_path, monkeypatch)
    stack = adopt(tmp_path, folder)
    calls = []

    def run(argv, **kw):
        calls.append((argv, kw))
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    environ = {"HOME": str(tmp_path), "KEEP": "1"}
    assert server_compose.start(folder, environ, run) == ""
    assert server_compose.stop(folder, environ, run) == ""
    assert [argv for argv, _ in calls] == [
        stack_init.compose(stack, *HIVE_LISTING),
        stack_init.compose(stack, "pull", "swarm", "api", "controller"),
        stack_init.compose(stack, "up", "-d", "swarm"),
        stack_init.compose(stack, "up", "-d", "api", "controller"),
        stack_init.compose(stack, "stop", "swarm"),
    ]
    assert "--file" in calls[0][0] and str(stack / "deploy" / "compose" / "adopt.yaml") in calls[0][0]
    assert [(kw["env"], kw["capture_output"], kw["text"], kw["check"], kw["timeout"]) for _, kw in calls] == [
        (environ, True, True, False, timeout) for timeout in (10, 120, 120, 120, 120)
    ]


SWARM_IMAGE = "ghcr.io/the-cloud-clockwork/agentihooks-swarm:"


def stack_services() -> dict[str, dict[str, object]]:
    return yaml.safe_load((stack_init.BUNDLED / "compose.yaml").read_text())["services"]


def swarm_image_services() -> list[str]:
    return [
        name
        for name, spec in stack_services().items()
        if str(spec.get("image", "")).startswith(SWARM_IMAGE) and not spec.get("profiles")
    ]


@pytest.mark.feature("adopted-stack-update-recreates-every-swarm-image-service")
def test_an_adopted_stack_update_pulls_and_recreates_every_swarm_image_service(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = shared(tmp_path, monkeypatch)
    stack = adopt(tmp_path, folder)
    calls: list[list[str]] = []

    def run(argv: list[str], **kw: object) -> subprocess.CompletedProcess[str]:
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    environ = {"HOME": str(tmp_path)}
    assert server_compose.start(folder, environ, run) == ""
    assert server_compose.stop(folder, environ, run) == ""
    expected = swarm_image_services()
    profiled = {name for name, spec in stack_services().items() if spec.get("profiles")}
    assert {"swarm", "api", "controller"} <= set(expected)
    assert "hive" in profiled
    prefix = len(stack_init.compose(stack))
    listing, pull, up, side, stop = calls
    assert listing == stack_init.compose(stack, *HIVE_LISTING)
    assert pull[prefix] == "pull" and sorted(pull[prefix + 1 :]) == sorted(expected)
    assert up[prefix:] == ["up", "-d", "swarm"] and side[prefix : prefix + 2] == ["up", "-d"]
    assert sorted(["swarm", *side[prefix + 2 :]]) == sorted(expected)
    assert not profiled & {*pull[prefix + 1 :], *side[prefix + 2 :]}
    assert stop[prefix:] == ["stop", "swarm"]


@pytest.mark.feature("adopted-stack-update-recreates-every-swarm-image-service")
def test_an_adopted_stack_update_never_fails_the_ledger_start_on_api_or_controller(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = shared(tmp_path, monkeypatch)
    stack = adopt(tmp_path, folder)
    side = stack_init.compose(stack, "up", "-d", "api", "controller")
    calls: list[list[str]] = []
    failing: list[list[str]] = [side]

    def run(argv: list[str], **kw: object) -> subprocess.CompletedProcess[str]:
        calls.append(argv)
        code = 1 if argv in failing else 0
        return subprocess.CompletedProcess(argv, code, stdout="", stderr="dependency failed to start" if code else "")

    environ = {"HOME": str(tmp_path)}
    assert server_compose.start(folder, environ, run) == ""
    assert calls[-1] == side
    assert capsys.readouterr().err == "api and controller were not brought up: dependency failed to start\n"
    calls.clear()
    failing[:] = [stack_init.compose(stack, "up", "-d", "swarm")]
    assert server_compose.start(folder, environ, run) == "dependency failed to start"
    assert side not in calls


@pytest.mark.feature("adopted-stack-update-recreates-a-running-hive-endpoint")
def test_an_adopted_stack_update_recreates_the_hive_endpoint_when_compose_lists_it_running(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    folder = shared(tmp_path, monkeypatch)
    stack = adopt(tmp_path, folder)
    listing = stack_init.compose(stack, *HIVE_LISTING)
    calls: list[tuple[list[str], object]] = []

    def run(argv: list[str], **kw: object) -> subprocess.CompletedProcess[str]:
        calls.append((argv, kw["timeout"]))
        return subprocess.CompletedProcess(argv, 0, stdout="hive\n" if argv == listing else "", stderr="")

    assert server_compose.start(folder, {"HOME": str(tmp_path)}, run) == ""
    assert calls == [
        (listing, 10),
        (stack_init.compose(stack, "pull", "swarm", "api", "controller", "hive"), 120),
        (stack_init.compose(stack, "up", "-d", "swarm"), 120),
        (stack_init.compose(stack, "up", "-d", "api", "controller"), 120),
        (stack_init.compose(stack, "up", "-d", "hive"), 120),
    ]


@pytest.mark.feature("adopted-stack-update-recreates-a-running-hive-endpoint")
def test_a_failed_hive_endpoint_up_never_holds_back_api_and_controller(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    folder = shared(tmp_path, monkeypatch)
    stack = adopt(tmp_path, folder)
    listing = stack_init.compose(stack, *HIVE_LISTING)
    hive_up = stack_init.compose(stack, "up", "-d", "hive")
    calls: list[list[str]] = []

    def run(argv: list[str], **kw: object) -> subprocess.CompletedProcess[str]:
        calls.append(argv)
        stdout = "hive\n" if argv == listing else ""
        stderr = "bind: address already in use" if argv == hive_up else ""
        return subprocess.CompletedProcess(argv, int(argv == hive_up), stdout=stdout, stderr=stderr)

    assert server_compose.start(folder, {"HOME": str(tmp_path)}, run) == ""
    assert calls[-2:] == [stack_init.compose(stack, "up", "-d", "api", "controller"), hive_up]
    assert capsys.readouterr().err == "hive was not brought up: bind: address already in use\n"


@pytest.mark.feature("adopted-stack-update-recreates-a-running-hive-endpoint")
@pytest.mark.parametrize(
    ("code", "stdout", "raised"),
    [
        (0, "", None),
        (0, "hives\n", None),
        (1, "hive\n", None),
        (0, "hive\n", OSError("docker: not found")),
        (0, "hive\n", subprocess.TimeoutExpired("docker", 10)),
    ],
    ids=["not_listed", "another_service_listed", "listing_failed", "docker_missing", "listing_hung"],
)
def test_an_adopted_stack_update_leaves_the_hive_endpoint_out_unless_compose_lists_it_running(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, code: int, stdout: str, raised: BaseException | None
) -> None:
    folder = shared(tmp_path, monkeypatch)
    stack = adopt(tmp_path, folder)
    listing = stack_init.compose(stack, *HIVE_LISTING)
    calls: list[list[str]] = []

    def run(argv: list[str], **kw: object) -> subprocess.CompletedProcess[str]:
        if argv != listing:
            calls.append(argv)
            return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")
        if raised:
            raise raised
        return subprocess.CompletedProcess(argv, code, stdout=stdout, stderr="")

    assert server_compose.start(folder, {"HOME": str(tmp_path)}, run) == ""
    assert calls == [
        stack_init.compose(stack, "pull", "swarm", "api", "controller"),
        stack_init.compose(stack, "up", "-d", "swarm"),
        stack_init.compose(stack, "up", "-d", "api", "controller"),
    ]


def test_an_adopted_folder_matches_through_a_symlink(tmp_path, monkeypatch):
    folder = shared(tmp_path, monkeypatch)
    link = tmp_path / "linked-ledger"
    link.symlink_to(folder)
    adopt(tmp_path, link)
    assert server_compose.adoption({}) == str(link)
    assert server_compose.adopted(folder, {})


def test_adoption_is_read_from_the_agentihooks_home_the_caller_names(tmp_path, monkeypatch):
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path / "default"))
    monkeypatch.delenv("AGENTIHOOKS_HOME", raising=False)
    folder = tmp_path / "scratch-ledger"
    stack = tmp_path / "custom" / "swarm-stack"
    stack.mkdir(parents=True)
    (stack / ".env").write_text(f"SWARM_ADOPT_LEDGER_DIR={folder}\n")
    environ = {"AGENTIHOOKS_HOME": str(tmp_path / "custom")}
    gone = tmp_path / "gone.yaml"
    assert server_compose.used(folder, environ, {}.get, gone)
    assert not server_compose.used(folder, {}, {}.get, gone)
    calls = []

    def run(argv, **kw):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    assert server_compose.start(folder, environ, run) == ""
    assert calls == [
        stack_init.compose(stack, *HIVE_LISTING),
        stack_init.compose(stack, "pull", "swarm", "api", "controller"),
        stack_init.compose(stack, "up", "-d", "swarm"),
        stack_init.compose(stack, "up", "-d", "api", "controller"),
    ]


def test_an_adoption_of_another_folder_refuses_rather_than_restoring_the_old_service(tmp_path, monkeypatch):
    folder = shared(tmp_path, monkeypatch)
    elsewhere = tmp_path / "elsewhere"
    adopt(tmp_path, elsewhere)
    calls = []

    def run(argv, **kw):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    refusal = f"the swarm stack adopts {elsewhere}, not {folder}; the legacy ledger service stays down"
    assert server_compose.start(folder, {}, run) == refusal
    assert server_compose.stop(folder, {}, run) == refusal
    assert calls == []
    assert server_compose.used(folder, {}, {}.get, tmp_path / "gone.yaml")
    assert not server_compose.used(tmp_path / "scratch", {}, {}.get, tmp_path / "gone.yaml")
    assert server_compose.adoption({"AGENTIHOOKS_HOME": str(tmp_path / "none")}) == ""


def test_an_adopted_ledger_restart_never_restores_the_old_service(tmp_path, monkeypatch, ledger_port):
    folder = shared(tmp_path, monkeypatch)
    stack = adopt(tmp_path, folder)
    monkeypatch.delenv("AGENTIHOOKS_HOME", raising=False)
    monkeypatch.delenv("LEDGER_SERVER_RUNTIME", raising=False)
    monkeypatch.setattr(server.core, "LEDGER_DIR", folder)
    monkeypatch.setattr(server, "PIDFILE", folder / ".server.pid")
    monkeypatch.setattr(server, "LOGFILE", folder / ".server.log")
    monkeypatch.setattr(server, "BASE", f"http://127.0.0.1:{ledger_port}")
    calls = []

    def run(argv, **kw):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    monkeypatch.setattr(server.server_compose, "start", functools.partial(server_compose.start, run=run))
    monkeypatch.setattr(server.server_compose, "stop", functools.partial(server_compose.stop, run=run))
    answers = iter([None, str(folder)])
    monkeypatch.setattr(server.ledger_link, "serving", lambda **kw: next(answers))
    with patch.object(server.subprocess, "Popen") as spawn:
        server.stop()
        server.ensure()
    spawn.assert_not_called()
    assert calls == [
        stack_init.compose(stack, "stop", "swarm"),
        stack_init.compose(stack, *HIVE_LISTING),
        stack_init.compose(stack, "pull", "swarm", "api", "controller"),
        stack_init.compose(stack, "up", "-d", "swarm"),
        stack_init.compose(stack, "up", "-d", "api", "controller"),
    ]
    assert not any(str(server_compose.COMPOSE_FILE) in argv or "ledger" in argv for argv in calls)


@pytest.mark.feature("compose-ledger-ensure-starts-front-and-api")
def test_compose_runs_with_the_folder_the_code_and_this_user(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls = []

    def run(argv: list[str], **kw: object) -> subprocess.CompletedProcess[str]:
        calls.append((argv, kw))
        return subprocess.CompletedProcess(argv, 0, stdout="", stderr="")

    monkeypatch.setattr(server_compose.os, "getuid", lambda: 1234)
    monkeypatch.setattr(server_compose.os, "getgid", lambda: 5678)
    assert server_compose.start(tmp_path, {"HOME": "/h", "KEEP": "1"}, run) == ""
    assert server_compose.stop(tmp_path, {"HOME": "/h"}, run) == ""
    compose = ["docker", "compose", "-f", str(server_compose.COMPOSE_FILE)]
    assert [argv for argv, _ in calls] == [
        [*compose, "pull", "ledger", "api", "front"],
        [*compose, "up", "-d", "ledger", "api", "front"],
        [*compose, "stop", "ledger", "api", "front"],
    ]
    first = calls[0][1]
    assert first["env"] == {
        "HOME": "/h",
        "KEEP": "1",
        "LEDGER_DIR": str(tmp_path),
        "LEDGER_CODE": str(server_compose.ROOT),
        "LEDGER_UID": "1234",
        "LEDGER_GID": "5678",
    }
    assert (first["capture_output"], first["text"], first["check"], first["timeout"]) == (True, True, False, 120)
    assert calls[1][1] == first
    assert calls[2][1]["env"]["LEDGER_DIR"] == str(tmp_path)


def test_a_failed_or_hung_compose_names_its_error(tmp_path):
    def failed(argv, **kw):
        return subprocess.CompletedProcess(argv, 1, stdout="", stderr="x" * 300 + " no such image\n")

    def silent(argv, **kw):
        return subprocess.CompletedProcess(argv, 3, stdout="", stderr="")

    def hung(argv, **kw):
        raise subprocess.TimeoutExpired(argv, 120)

    def missing(argv, **kw):
        raise FileNotFoundError("docker")

    assert server_compose.start(tmp_path, {}, failed) == ("x" * 300 + " no such image")[-200:]
    assert server_compose.start(tmp_path, {}, silent) == "docker compose exit code 3"
    assert "timed out" in server_compose.start(tmp_path, {}, hung)
    assert server_compose.stop(tmp_path, {}, missing) == "docker"


@pytest.mark.feature("compose-ledger-start-pulls-image")
def test_a_failed_pull_still_starts_the_service_on_its_local_image(tmp_path: Path) -> None:
    calls: list[list[str]] = []

    def run(argv: list[str], **kw: object) -> subprocess.CompletedProcess[str]:
        calls.append(argv)
        refused = "pull" in argv
        return subprocess.CompletedProcess(
            argv, int(refused), stdout="", stderr="registry unreachable" if refused else ""
        )

    assert server_compose.start(tmp_path, {}, run) == ""
    compose = ["docker", "compose", "-f", str(server_compose.COMPOSE_FILE)]
    assert calls == [[*compose, "pull", "ledger", "api", "front"], [*compose, "up", "-d", "ledger", "api", "front"]]


def test_compose_defaults_reach_the_real_environment_docker_and_runner():
    def defaults(function):
        return {name: p.default for name, p in inspect.signature(function).parameters.items() if name != "folder"}

    assert defaults(server_compose.used) == {
        "environ": os.environ,
        "which": shutil.which,
        "compose_file": server_compose.COMPOSE_FILE,
    }
    assert (
        defaults(server_compose.start)
        == defaults(server_compose.stop)
        == {
            "environ": os.environ,
            "run": subprocess.run,
        }
    )
    assert (server_compose.TIMEOUT_S, server_compose.ERROR_KEPT) == (120, 200)


@pytest.fixture
def compose_server(tmp_path, monkeypatch, ledger_port):
    monkeypatch.setattr(server.core, "LEDGER_DIR", tmp_path)
    monkeypatch.setattr(server, "PIDFILE", tmp_path / ".server.pid")
    monkeypatch.setattr(server, "LOGFILE", tmp_path / ".server.log")
    monkeypatch.setattr(server, "PORT", ledger_port)
    monkeypatch.setattr(server, "BASE", f"http://127.0.0.1:{ledger_port}")
    monkeypatch.setattr(server.server_compose, "used", lambda folder: folder == tmp_path)
    return tmp_path


def test_ensure_starts_the_shared_server_through_compose_and_never_spawns_it(compose_server, monkeypatch, capsys):
    answers = iter([None, None, str(compose_server)])
    monkeypatch.setattr(server.ledger_link, "serving", lambda **kw: next(answers))
    started, waited = [], []
    monkeypatch.setattr(server.server_compose, "start", lambda folder: started.append(folder) or "")
    monkeypatch.setattr(server, "wait_for", lambda folder: waited.append(folder) or 5.0)
    with patch.object(server.subprocess, "Popen") as spawn:
        server.ensure()
    spawn.assert_not_called()
    assert started == waited == [compose_server]
    assert capsys.readouterr().out == f"{server.BASE}\n"


def test_ensure_waits_past_the_compose_timeout_for_the_container(compose_server):
    assert server.COMPOSE_WAIT == 180.0 > server_compose.TIMEOUT_S
    assert server.wait_for(compose_server) == 180.0
    assert server.wait_for(compose_server / "scratch") == server.SERVER_WAIT


def test_a_compose_start_that_fails_ends_ensure_with_its_error(compose_server, monkeypatch):
    monkeypatch.setattr(server.ledger_link, "serving", lambda **kw: None)
    monkeypatch.setattr(server.server_compose, "start", lambda folder: "no such image")
    monkeypatch.setattr(server, "COMPOSE_WAIT", 0.5)
    with pytest.raises(SystemExit, match="could not start the ledger service: no such image"):
        server.ensure()


@pytest.mark.feature("reload-successor-imports-hub-before-ready")
def test_a_successor_that_cannot_import_the_hub_never_reports_ready(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def announce(payload: bytes = b"") -> None:
        pytest.fail(f"the successor reported ready before importing the hub: {payload!r}")

    monkeypatch.setattr(server.core, "LEDGER_DIR", tmp_path)
    monkeypatch.setattr(server.server_handoff, "inherited", lambda: object())
    monkeypatch.setattr(server.server_handoff, "announce", announce)
    monkeypatch.setattr(server, "warm_modules", lambda: None)
    monkeypatch.setattr(server, "warm", lambda: None)
    monkeypatch.setattr(server, "warm_streams", lambda: [])
    monkeypatch.setattr(server, "stored", SimpleNamespace(generations=lambda: {}))
    monkeypatch.delattr(importlib.import_module("scripts.hub"), "projector", raising=False)
    monkeypatch.setitem(sys.modules, "scripts.hub.projector", None)
    with pytest.raises(ModuleNotFoundError, match="scripts.hub.projector"):
        server.serve()


def test_a_bare_start_waits_while_the_port_or_the_old_server_is_still_there(tmp_path, monkeypatch):
    monkeypatch.setattr(server.core, "LEDGER_DIR", tmp_path)
    for held, alive in ((True, False), (False, True)):
        monkeypatch.setattr(server, "port_held", lambda held=held: held)
        monkeypatch.setattr(server, "server_process_alive", lambda alive=alive: alive)
        with patch.object(server.subprocess, "Popen") as spawn:
            assert server.start_server(False) is False
        spawn.assert_not_called()


def test_stop_stops_the_compose_service_and_clears_its_pidfile(compose_server, monkeypatch, capsys):
    (compose_server / ".server.pid").write_text("4194999")
    stopped = []
    monkeypatch.setattr(server.server_compose, "stop", lambda folder: stopped.append(folder) or "")
    monkeypatch.setattr(server.os, "kill", lambda *a: pytest.fail("a compose server is stopped through compose"))
    server.stop()
    assert stopped == [compose_server]
    assert capsys.readouterr().out == "stopped\n"
    assert not (compose_server / ".server.pid").exists()


def running_as_server(child):
    cmdline = Path(f"/proc/{child.pid}/cmdline")
    argv = b"".join(os.fsencode(arg) + b"\0" for arg in child.args)
    deadline = time.monotonic() + 5
    while cmdline.read_bytes() != argv:
        assert time.monotonic() < deadline, "the child never showed the server command line"
        time.sleep(0.01)


def test_stop_also_ends_a_bare_server_left_from_before_the_cutover(compose_server, monkeypatch):
    monkeypatch.setattr(server.server_compose, "stop", lambda folder: "")
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)", "ledger_server.py"])
    try:
        running_as_server(child)
        (compose_server / ".server.pid").write_text(str(child.pid))
        server.stop()
        assert child.wait(timeout=5) == -signal.SIGTERM
    finally:
        child.kill()
        child.wait(timeout=5)


def test_a_compose_stop_that_fails_names_its_error(compose_server, monkeypatch):
    monkeypatch.setattr(server.server_compose, "stop", lambda folder: "daemon down")
    with pytest.raises(SystemExit, match="could not stop the ledger service: daemon down"):
        server.stop()


def bare_handler(path, refused=False):
    handler = api_service.WriteHandler.__new__(api_service.WriteHandler)
    handler.path = path
    sent = []
    handler.send = lambda code, body, ctype: sent.append((code, body, ctype))
    handler.refused = lambda slug=None: refused
    return handler, sent


def test_a_probe_write_lands_under_the_ledger_write_lock(tmp_path, monkeypatch):
    monkeypatch.setattr(server.core, "LEDGER_DIR", tmp_path)
    monkeypatch.setattr(server.core, "now_ms", lambda: 1234)
    written = []
    monkeypatch.setattr(
        server.core, "atomic_write", lambda path, text: written.append((path, text, server.core.LOCK.locked()))
    )
    handler, sent = bare_handler("/healthz?probe=1")
    handler.do_POST()
    assert written == [(tmp_path / ".healthz", "1234", True)]
    assert not server.core.LOCK.locked()
    assert sent == [(200, json.dumps({"dir": str(tmp_path)}), "application/json")]


def test_a_refused_probe_writes_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(server.core, "LEDGER_DIR", tmp_path)
    handler, sent = bare_handler("/healthz", refused=True)
    handler.do_POST()
    assert sent == []
    assert not (tmp_path / ".healthz").exists()


def test_post_routes_pick_the_probe_media_and_artifact_writers():
    handler, _ = bare_handler("/")
    assert handler.post_route("/healthz") == handler.probe_write
    media = handler.post_route("/api/media/s/x")
    assert (media.func, media.args) == (handler.post_media, ("s/x",))
    artifact = handler.post_route("/api/artifacts/s")
    assert (artifact.func, artifact.args) == (handler.post_artifact, ("s",))
    assert handler.post_route("/api/bin") is None
    assert handler.post_route("/healthz/") is None


def test_the_server_exits_when_it_cannot_start_a_request_thread(monkeypatch: pytest.MonkeyPatch) -> None:
    exits = []
    monkeypatch.setattr(server.os, "_exit", exits.append)
    httpd = server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler, bind_and_activate=False)

    def refused(self) -> None:
        raise RuntimeError("can't start new thread")

    monkeypatch.setattr(server.threading.Thread, "start", refused)
    monkeypatch.setattr(server.threading.Thread, "join", lambda self: None)
    httpd.process_request(None, ("127.0.0.1", 1))
    httpd.server_close()
    assert exits == [server.THREADS_EXHAUSTED] == [75]
    assert issubclass(server.ThreadingHTTPServer, http.server.ThreadingHTTPServer)


def test_a_request_thread_that_starts_keeps_the_server_running(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(server.os, "_exit", lambda code: pytest.fail("the server exits only when no thread starts"))
    started, joined = [], []
    monkeypatch.setattr(server.threading.Thread, "start", lambda self: started.append(self))
    monkeypatch.setattr(server.threading.Thread, "join", lambda self: joined.append(self))
    httpd = server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler, bind_and_activate=False)
    request = object()
    httpd.process_request(request, ("127.0.0.1", 1))
    httpd.server_close()
    assert [thread._args for thread in started] == [(request, ("127.0.0.1", 1))]
    assert joined == started
