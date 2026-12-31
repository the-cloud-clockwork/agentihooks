import signal
import subprocess
import time
from pathlib import Path
from unittest.mock import patch

import pytest

from scripts import master_claude_login as login
from scripts.terminate_agent import Process, Session, main, resolve, validate


def process(pid, *, ppid=1, pgid=None, sid=None, start=100, comm="claude", argv=()):
    group = pid if pgid is None else pgid
    return Process(pid, ppid, group, group if sid is None else sid, start, "S", comm, tuple(argv))


def session(session_id="uuid-1", name="engineer", item=None, target="claude"):
    item = item or process(200, pgid=190, sid=190, argv=("claude", "--name", name))
    return Session(session_id, target, name, item, "/repo", "alive")


def test_resolve_exact_name_uuid_and_pid():
    item = session()
    assert resolve([item], "engineer", "any") == item
    assert resolve([item], "uuid-1", "claude") == item
    assert resolve([item], "200", "claude") == item


def test_resolve_duplicate_name_requires_uuid():
    items = [session("uuid-1", item=process(200)), session("uuid-2", item=process(201))]
    with pytest.raises(ValueError, match="ambiguous"):
        resolve(items, "engineer", "claude")


def test_validate_rejects_shared_process_without_override(monkeypatch):
    item = session()
    other = session("uuid-2")
    table = {
        100: process(100, comm="python", argv=("python",)),
        190: process(190, pgid=190, sid=190, comm="bash", argv=("bash", "launcher")),
        200: item.process,
    }
    monkeypatch.setattr("scripts.terminate_agent.processes", lambda proc=Path("/proc"): table)
    monkeypatch.setattr("scripts.terminate_agent.os.getpid", lambda: 100)
    with pytest.raises(ValueError, match="shared"):
        validate(item, [item, other])


@pytest.mark.parametrize("state", ["Z", "X"])
def test_validate_leaves_out_group_members_that_ended(monkeypatch, state):
    item = session()
    ended = Process(201, 200, 190, 190, 100, state, "node", ("node",))
    table = {100: process(100, comm="python", argv=("python",)), 200: item.process, 201: ended}
    monkeypatch.setattr("scripts.terminate_agent.processes", lambda proc=Path("/proc"): table)
    monkeypatch.setattr("scripts.terminate_agent.os.getpid", lambda: 100)
    assert validate(item, [item]) == [item.process]


@pytest.mark.parametrize("state", ["Z", "X"])
def test_validate_refuses_a_dead_target_with_a_live_sibling(monkeypatch, state):
    item = session()
    ended = Process(200, 1, 190, 190, 100, state, "claude", item.process.argv)
    sibling = process(201, ppid=200, pgid=190, sid=190, comm="node", argv=("node",))
    table = {100: process(100, comm="python"), 200: ended, 201: sibling}
    monkeypatch.setattr("scripts.terminate_agent.processes", lambda proc=Path("/proc"): table)
    monkeypatch.setattr("scripts.terminate_agent.os.getpid", lambda: 100)
    with pytest.raises(ValueError) as error:
        validate(item, [item], force_shared=True)
    assert str(error.value) == "target process has ended"


@pytest.mark.parametrize("state", ["Z", "X"])
@pytest.mark.parametrize("registered", [False, True])
def test_sessions_omit_a_dead_agent_with_a_live_sibling(tmp_path, state, registered):
    from scripts.terminate_agent import sessions

    ended = Process(200, 1, 190, 190, 100, state, "claude", ("claude",))
    sibling = process(201, ppid=200, pgid=190, sid=190, argv=("claude", "--name", "sibling"))
    registry = {"dead": {"pid": 200, "status": "alive"}} if registered else {}
    with patch("scripts.terminate_agent.processes", return_value={200: ended, 201: sibling}):
        found = sessions(tmp_path / "proc", registry=registry)
    assert [item.process.pid for item in found] == [201]


def test_sessions_omit_a_registered_non_agent_process(tmp_path):
    from scripts.terminate_agent import sessions

    item = process(200, comm="python", argv=("python",))
    registry = {"non-agent": {"pid": 200, "status": "alive"}}
    with patch("scripts.terminate_agent.processes", return_value={200: item}):
        assert sessions(tmp_path / "proc", registry=registry) == []


@pytest.mark.parametrize("flag", ["-p", "--print"])
def test_sessions_omit_an_unregistered_print_mode_claude(tmp_path, flag):
    from scripts.terminate_agent import sessions

    printing = process(200, argv=("claude", flag, "hello"))
    interactive = process(201, argv=("claude", "--name", "kept"))
    with patch("scripts.terminate_agent.processes", return_value={200: printing, 201: interactive}):
        found = sessions(tmp_path / "proc", registry={})
    assert [item.process.pid for item in found] == [201]


@pytest.mark.feature("session-names-one-read")
def test_the_names_of_all_sessions_are_resolved_in_one_read_without_the_empty_ones(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.swarm import naming
    from scripts.terminate_agent import sessions

    reads: list[list[str]] = []

    class Names(naming.NameRegistry):
        def resolve_many(self, names: list[str]) -> dict[str, str]:
            reads.append(sorted(names))
            return {name: {"old": "new"}.get(name, name) for name in names}

        def resolve(self, name: str, reader: object = None) -> str:
            raise AssertionError(f"{name!r} was asked for by itself")

    monkeypatch.setattr(naming, "registry", lambda: Names(None))
    table = {
        200: process(200, argv=("claude", "--name", "old")),
        201: process(201, argv=("claude", "--name", "old")),
        202: process(202, argv=("claude", "--name", "kept")),
        203: process(203, argv=("claude",)),
    }
    with patch("scripts.terminate_agent.processes", return_value=table):
        found = sessions(tmp_path / "proc", registry={})
    assert sorted((item.process.pid, item.name) for item in found) == [
        (200, "new"),
        (201, "new"),
        (202, "kept"),
        (203, ""),
    ]
    assert reads == [["kept", "old"]]


@pytest.mark.parametrize("state,alive", [("S", True), ("Z", False), ("X", False)])
def test_alive_counts_a_zombie_or_a_process_being_reaped_as_ended(monkeypatch, state, alive):
    from scripts.terminate_agent import _alive

    current = Process(7, 1, 7, 7, 100, state, "claude", ())
    monkeypatch.setattr("scripts.terminate_agent._process", lambda pid, proc: current)
    assert _alive({7: (100, "claude")}, Path("/proc")) == ([current] if alive else [])


def test_main_dry_run_sends_no_signal(monkeypatch, capsys):
    item = session(name="engineer-270926-2337-b")
    monkeypatch.setattr("scripts.terminate_agent.sessions", lambda: [item])
    monkeypatch.setattr(
        "scripts.terminate_agent.validate", lambda selected, items, force_shared=False: [selected.process]
    )
    with patch("scripts.terminate_agent.os.killpg") as killpg:
        assert main(["engineer-270926-2337-b", "--type", "claude", "--dry-run"]) == 0
    killpg.assert_not_called()
    assert "result=validated signal=none" in capsys.readouterr().out


def test_main_terminates_after_validation(monkeypatch, capsys):
    item = session()
    monkeypatch.setattr("scripts.terminate_agent.sessions", lambda: [item])
    monkeypatch.setattr(
        "scripts.terminate_agent.validate", lambda selected, items, force_shared=False: [selected.process]
    )
    monkeypatch.setattr("scripts.terminate_agent.terminate", lambda selected, members, timeout: True)
    assert main(["uuid-1", "--type", "claude"]) == 0
    assert "result=terminated escalation=SIGKILL" in capsys.readouterr().out


def _ends_with_lock(monkeypatch, target: str, waits: list[float], renewal_ends: bool) -> list[bool]:
    """End a session while a login slot renews; whether the renewal still ran at each signal."""
    lock = login.home(2) / ".oauth_refresh.lock"
    lock.mkdir(parents=True)
    held: list[bool] = []

    def sleep(seconds: float) -> None:
        waits.append(seconds)
        if renewal_ends:
            lock.rmdir()

    def end(selected, members, timeout) -> bool:
        held.append(lock.exists())
        return False

    item = session(target=target)
    monkeypatch.setattr("scripts.terminate_agent.sessions", lambda: [item])
    monkeypatch.setattr(
        "scripts.terminate_agent.validate", lambda selected, items, force_shared=False: [selected.process]
    )
    monkeypatch.setattr("scripts.terminate_agent._ask_hold", lambda selected, args: None)
    monkeypatch.setattr("scripts.terminate_agent.terminate", end)
    monkeypatch.setattr(login.time, "sleep", sleep)
    assert main(["uuid-1", "--type", target]) == 0
    return held


@pytest.mark.feature("session-end-waits-login-renewal")
def test_a_session_ends_only_after_a_running_login_renewal(monkeypatch):
    waits: list[float] = []
    assert _ends_with_lock(monkeypatch, "claude", waits, renewal_ends=True) == [False]
    assert len(waits) == 1


@pytest.mark.feature("session-end-waits-login-renewal")
def test_a_lock_left_behind_holds_the_end_of_a_session_no_longer_than_the_limit(monkeypatch):
    monkeypatch.setattr(login, "RENEWAL_WAIT_S", 0.0)
    assert _ends_with_lock(monkeypatch, "claude", [], renewal_ends=False) == [True]


@pytest.mark.feature("session-end-waits-login-renewal")
def test_a_codex_session_waits_for_no_claude_login(monkeypatch):
    waits: list[float] = []
    assert _ends_with_lock(monkeypatch, "codex", waits, renewal_ends=False) == [True]
    assert waits == []


@pytest.mark.parametrize(
    ("environ", "recorded"),
    [
        (("rig", "engineer@a1b2c3-0001"), [("rig", "engineer@a1b2c3-0001")]),
        (("", "engineer@a1b2c3-0001"), []),
        (("rig", ""), []),
    ],
)
def test_main_records_a_deliberate_exit_for_a_terminated_swarm_agent(monkeypatch, capsys, environ, recorded):
    item = session()
    seen, order = [], []
    store = object()
    monkeypatch.setattr("scripts.terminate_agent.sessions", lambda: [item])
    monkeypatch.setattr(
        "scripts.terminate_agent.validate", lambda selected, items, force_shared=False: [selected.process]
    )
    monkeypatch.setattr("scripts.terminate_agent.herdr_pane", lambda pid: ("", ""))

    def environ_of(pid, keys, proc=Path("/proc")):
        assert pid == 200
        if keys == ("AGENTIHOOKS_SWARM", "AGENTIHOOKS_AGENT_NAME"):
            order.append("environ")
            return environ
        return tuple("" for _ in keys)

    def stop(selected, members, timeout):
        order.append("terminate")
        return False

    def record(target, slug, name, at):
        assert target is store
        assert isinstance(at, int) and at > 0
        order.append("record")
        seen.append((slug, name))

    monkeypatch.setattr("scripts.terminate_agent.agent_environ", environ_of)
    monkeypatch.setattr("scripts.terminate_agent.terminate", stop)
    monkeypatch.setattr("scripts.swarm.store.connect", lambda: store)
    monkeypatch.setattr("scripts.swarm.deliberate_exit.record", record)

    assert main(["uuid-1", "--type", "claude"]) == 0

    assert seen == recorded
    out = capsys.readouterr().out
    if recorded:
        assert order == ["environ", "record", "terminate"]
        assert "swarm_exit=recorded" in out.splitlines()
    else:
        assert "swarm_exit" not in out


@pytest.mark.parametrize("where", ["connect", "write"])
def test_main_reports_a_deliberate_exit_the_swarm_store_refused(monkeypatch, capsys, where):
    from scripts.storage.errors import StoreError
    from scripts.swarm.store import Unreachable

    item = session()
    monkeypatch.setattr("scripts.terminate_agent.sessions", lambda: [item])
    monkeypatch.setattr(
        "scripts.terminate_agent.validate", lambda selected, items, force_shared=False: [selected.process]
    )
    monkeypatch.setattr("scripts.terminate_agent.herdr_pane", lambda pid: ("", ""))
    monkeypatch.setattr("scripts.terminate_agent.agent_environ", lambda pid, keys, proc=Path("/proc"): ("rig", "e@1"))
    monkeypatch.setattr("scripts.terminate_agent.terminate", lambda selected, members, timeout: False)

    def refuse(*args):
        raise Unreachable("down") if where == "connect" else StoreError("down")

    monkeypatch.setattr("scripts.swarm.store.connect", refuse if where == "connect" else lambda: object())
    monkeypatch.setattr("scripts.swarm.deliberate_exit.record", refuse)

    assert main(["uuid-1", "--type", "claude"]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert "swarm_exit=not-recorded (down)" in lines
    assert "result=terminated escalation=none" in lines


def test_main_withdraws_the_deliberate_exit_when_the_terminate_fails(monkeypatch, capsys):
    item = session()
    store = object()
    taken = []
    monkeypatch.setattr("scripts.terminate_agent.sessions", lambda: [item])
    monkeypatch.setattr(
        "scripts.terminate_agent.validate", lambda selected, items, force_shared=False: [selected.process]
    )
    monkeypatch.setattr("scripts.terminate_agent.herdr_pane", lambda pid: ("", ""))
    monkeypatch.setattr("scripts.terminate_agent.agent_environ", lambda pid, keys, proc=Path("/proc"): ("rig", "e@1"))
    monkeypatch.setattr("scripts.swarm.store.connect", lambda: store)
    monkeypatch.setattr("scripts.swarm.deliberate_exit.record", lambda target, slug, name, at: None)
    monkeypatch.setattr(
        "scripts.swarm.deliberate_exit.take", lambda target, slug, name: taken.append((target, slug, name))
    )

    def fail(selected, members, timeout):
        raise RuntimeError("target processes survived SIGKILL: 200")

    monkeypatch.setattr("scripts.terminate_agent.terminate", fail)

    assert main(["uuid-1", "--type", "claude"]) == 1
    assert taken == [(store, "rig", "e@1")]
    assert "terminate-agent: target processes survived SIGKILL: 200" in capsys.readouterr().err


def test_a_failed_terminate_withdraws_no_exit_when_none_was_recorded(monkeypatch):
    from scripts.terminate_agent import _withdraw_exit

    monkeypatch.setattr("scripts.swarm.store.connect", lambda: pytest.fail("no store call without a mark"))

    _withdraw_exit("", "e@1")
    _withdraw_exit("rig", "")


def test_a_withdrawal_the_swarm_store_refuses_is_reported(monkeypatch, capsys):
    from scripts.swarm.store import Unreachable
    from scripts.terminate_agent import _withdraw_exit

    def refuse():
        raise Unreachable("down")

    monkeypatch.setattr("scripts.swarm.store.connect", refuse)

    _withdraw_exit("rig", "e@1")

    assert capsys.readouterr().out.splitlines() == ["swarm_exit=not-withdrawn (down)"]


@pytest.mark.parametrize(
    ("environ", "refused", "expected"),
    [
        (("rig", "e@1"), False, ("rig", "e@1")),
        (("rig", "e@1"), True, ("", "")),
        (("", "e@1"), False, ("", "")),
        (("rig", ""), False, ("", "")),
    ],
)
def test_mark_exit_returns_the_mark_it_recorded(monkeypatch, environ, refused, expected):
    from scripts.swarm.store import Unreachable
    from scripts.terminate_agent import _mark_exit

    seen = []

    def record(target, slug, name, at):
        if refused:
            raise Unreachable("down")
        seen.append((slug, name, at))

    monkeypatch.setattr("scripts.terminate_agent.agent_environ", lambda pid, keys, proc=Path("/proc"): environ)
    monkeypatch.setattr("scripts.terminate_agent.time.time", lambda: 1792607.25)
    monkeypatch.setattr("scripts.swarm.store.connect", lambda: object())
    monkeypatch.setattr("scripts.swarm.deliberate_exit.record", record)

    assert _mark_exit(200) == expected
    assert seen == ([("rig", "e@1", 1792607250)] if expected[0] else [])


def test_terminate_uses_process_group(monkeypatch):
    from scripts.terminate_agent import terminate

    item = session()
    calls = []
    monkeypatch.setattr("scripts.terminate_agent._alive", lambda identities, proc: [])
    monkeypatch.setattr("scripts.terminate_agent.os.killpg", lambda pgid, sig: calls.append((pgid, sig)))
    assert terminate(item, [item.process], 0.1) is False
    assert calls == [(190, signal.SIGTERM)]


def test_terminate_waits_for_the_group_to_exit(monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import Mock

    from scripts import terminate_agent

    item = session()
    alive = Mock(side_effect=[[item.process], [], [], []])
    monkeypatch.setattr(terminate_agent, "_alive", alive)
    monotonic = Mock(side_effect=[0.0, 0.0, 0.1])
    sleep = Mock()
    monkeypatch.setattr(terminate_agent, "time", SimpleNamespace(monotonic=monotonic, sleep=sleep))
    kill = Mock()
    monkeypatch.setattr(terminate_agent.os, "killpg", kill)

    assert terminate_agent.terminate(item, [item.process], 1) is False

    sleep.assert_called_once_with(0.1)
    kill.assert_called_once_with(item.process.pgid, signal.SIGTERM)
    assert alive.call_count == 4


def test_terminate_real_isolated_process_group():
    from scripts.terminate_agent import _process, terminate

    child = subprocess.Popen(["sleep", "30"], start_new_session=True)
    try:
        time.sleep(0.05)
        item = _process(child.pid, Path("/proc"))
        assert item is not None
        target = Session("probe", "claude", "probe", item, "", "alive")
        assert terminate(target, [item], 0.5) is False
        assert child.wait(timeout=1) == -signal.SIGTERM
    finally:
        if child.poll() is None:
            child.kill()
            child.wait()


def _herdr_env(tmp_path, pid: int, **env) -> Path:
    proc = tmp_path / "proc"
    (proc / str(pid)).mkdir(parents=True)
    raw = b"\0".join(f"{k}={v}".encode() for k, v in {"SECRET_TOKEN": "x", **env}.items()) + b"\0"
    (proc / str(pid) / "environ").write_bytes(raw)
    return proc


def test_the_herdr_pane_is_read_from_the_agent_environment(tmp_path):
    from scripts.terminate_agent import herdr_pane

    proc = _herdr_env(tmp_path, 200, HERDR_PANE_ID="w1:p7", HERDR_SOCKET_PATH="/s/herdr.sock")
    assert herdr_pane(200, proc) == ("w1:p7", "/s/herdr.sock")
    assert herdr_pane(201, proc) == ("", "")


@pytest.mark.feature("login-clock-leaves-used-slots")
def test_an_unreadable_environment_is_told_from_one_that_names_nothing(tmp_path: Path) -> None:
    from scripts.terminate_agent import agent_environ, read_environ

    proc = _herdr_env(tmp_path, 200, HERDR_PANE_ID="w1:p7")
    (proc / "201").mkdir()
    (proc / "201" / "environ").write_bytes(b"")
    asked = ("HERDR_PANE_ID", "HERDR_SOCKET_PATH")
    assert read_environ(200, asked, proc) == agent_environ(200, asked, proc) == ("w1:p7", "")
    for silent in (201, 202):
        assert read_environ(silent, asked, proc) is None
        assert agent_environ(silent, asked, proc) == ("", "")


def _terminate_in_herdr(monkeypatch, *extra):
    item = session()
    closed = []
    monkeypatch.setattr("scripts.terminate_agent.sessions", lambda: [item])
    monkeypatch.setattr(
        "scripts.terminate_agent.validate", lambda selected, items, force_shared=False: [selected.process]
    )
    monkeypatch.setattr("scripts.terminate_agent.terminate", lambda selected, members, timeout: False)
    monkeypatch.setattr("scripts.terminate_agent.herdr_pane", lambda pid: ("w1:p7", "/s/herdr.sock"))
    monkeypatch.setattr(
        "scripts.herdr_host._cli", lambda args, environ: closed.append((args, environ["HERDR_SOCKET_PATH"])) or {}
    )
    return main(["uuid-1", "--type", "claude", *extra]), closed


def test_terminating_an_agent_in_herdr_closes_its_pane(monkeypatch, capsys):
    rc, closed = _terminate_in_herdr(monkeypatch)
    out = capsys.readouterr().out
    assert rc == 0
    assert closed == [(["pane", "close", "w1:p7"], "/s/herdr.sock")]
    assert "pane_id=w1:p7" in out and "pane=closed" in out


@pytest.mark.parametrize("recorded_socket", [None, "", "/s/target.sock"])
def test_termination_does_not_close_a_matching_pane_on_the_caller_server(
    monkeypatch, tmp_path, capsys, recorded_socket
):
    from scripts import herdr_host, terminate_agent

    item = session()
    pane = "w1:p7"
    default_socket = str(Path.home() / ".config" / "herdr" / "herdr.sock")
    caller_socket = "/s/caller.sock"
    target_socket = recorded_socket or default_socket
    panes = {target_socket: {pane}, caller_socket: {pane}}
    target_env = {"HERDR_PANE_ID": pane}
    if recorded_socket is not None:
        target_env["HERDR_SOCKET_PATH"] = recorded_socket
    proc = _herdr_env(tmp_path, item.process.pid, **target_env)
    read_pane = terminate_agent.herdr_pane
    monkeypatch.setenv("HERDR_SOCKET_PATH", caller_socket)
    monkeypatch.setattr(terminate_agent, "sessions", lambda: [item])
    monkeypatch.setattr(terminate_agent, "validate", lambda selected, items, force_shared=False: [selected.process])
    monkeypatch.setattr(terminate_agent, "terminate", lambda selected, members, timeout: False)
    monkeypatch.setattr(terminate_agent, "herdr_pane", lambda pid: read_pane(pid, proc))
    monkeypatch.setattr(herdr_host, "binary", lambda: "herdr-test")

    def run(args, *, capture_output, text, env, timeout):
        assert args == ["herdr-test", "pane", "close", pane]
        endpoint = env.get("HERDR_SOCKET_PATH") or default_socket
        panes[endpoint].remove(pane)
        return subprocess.CompletedProcess(args, 0, stdout='{"result": {}}', stderr="")

    monkeypatch.setattr(herdr_host.subprocess, "run", run)
    assert main([item.session_id, "--type", "claude"]) == 0
    assert panes[target_socket] == set()
    assert panes[caller_socket] == {pane}
    assert capsys.readouterr().out.endswith("result=terminated escalation=none\npane_id=w1:p7 pane=closed\n")


def test_keep_pane_leaves_the_herdr_pane_open(monkeypatch, capsys):
    rc, closed = _terminate_in_herdr(monkeypatch, "--keep-pane")
    assert rc == 0 and closed == []
    assert "pane=kept" in capsys.readouterr().out


def test_a_pane_herdr_already_closed_counts_as_closed(monkeypatch, capsys):
    from scripts import herdr_host

    item = session()
    monkeypatch.setattr("scripts.terminate_agent.sessions", lambda: [item])
    monkeypatch.setattr(
        "scripts.terminate_agent.validate", lambda selected, items, force_shared=False: [selected.process]
    )
    monkeypatch.setattr("scripts.terminate_agent.terminate", lambda selected, members, timeout: False)
    monkeypatch.setattr("scripts.terminate_agent.herdr_pane", lambda pid: ("w1:p7", ""))

    def gone(args, environ):
        raise herdr_host.HerdrError("herdr pane close: pane w1:p7 not found")

    monkeypatch.setattr("scripts.herdr_host._cli", gone)
    assert main(["uuid-1", "--type", "claude"]) == 0
    assert "pane_id=w1:p7 pane=closed" in capsys.readouterr().out


def test_an_agent_without_a_name_argument_is_named_from_its_environment(tmp_path):
    from scripts.terminate_agent import sessions

    item = process(300, comm="codex", argv=("/bin/codex",))
    proc = _herdr_env(tmp_path, 300, AGENTIHOOKS_AGENT_NAME="smoke-codex")
    with patch("scripts.terminate_agent.processes", return_value={300: item}):
        found = sessions(proc, registry={})
    assert [(s.target, s.name) for s in found] == [("codex", "smoke-codex")]
    assert resolve(found, "smoke-codex", "codex").process.pid == 300


def test_claude_display_name_keeps_the_canonical_process_identity(tmp_path):
    from scripts.terminate_agent import sessions

    item = process(300, comm="claude", argv=("claude", "--name", "engineer-a1b2c3-0001"))
    proc = _herdr_env(tmp_path, 300, AGENTIHOOKS_AGENT_NAME="engineer@a1b2c3-0001")
    with patch("scripts.terminate_agent.processes", return_value={300: item}):
        found = sessions(proc, registry={})
    assert [(s.target, s.name) for s in found] == [("claude", "engineer@a1b2c3-0001")]
    assert resolve(found, "engineer@a1b2c3-0001", "claude").process.pid == 300
    assert resolve(found, "engineer-a1b2c3-0001", "claude").process.pid == 300


def test_a_child_agent_process_does_not_inherit_its_parents_name(tmp_path):
    from scripts.terminate_agent import sessions

    parent = process(300, comm="codex", argv=("/bin/codex",))
    child = process(301, ppid=300, comm="codex-code-mode", argv=("codex-code-mode",))
    proc = _herdr_env(tmp_path, 300, AGENTIHOOKS_AGENT_NAME="smoke-codex")
    (proc / "301").mkdir()
    (proc / "301" / "environ").write_bytes((proc / "300" / "environ").read_bytes())
    with patch("scripts.terminate_agent.processes", return_value={300: parent, 301: child}):
        found = sessions(proc, registry={})
    assert {s.process.pid: s.name for s in found} == {300: "smoke-codex", 301: ""}
    assert resolve(found, "smoke-codex", "codex").process.pid == 300


def _codex_registry(memories):
    return {
        "main-thread": {
            "status": "superseded",
            "pid": 300,
            "cwd": "/work/repo",
            "started_at": "2026-10-05T03:40:00Z",
        },
        "memory-helper": {
            "status": "alive",
            "pid": 300,
            "cwd": str(memories),
            "started_at": "2026-10-05T03:40:05Z",
        },
    }


def test_a_codex_session_lists_under_its_main_thread_not_its_memory_helper(tmp_path, monkeypatch):
    from scripts.terminate_agent import sessions

    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))
    memories = tmp_path / "codex" / "memories"
    item = process(300, comm="codex", argv=("/bin/codex",))
    proc = _herdr_env(tmp_path, 300, AGENTIHOOKS_AGENT_NAME="m5-codex")
    with patch("scripts.terminate_agent.processes", return_value={300: item}):
        found = sessions(proc, registry=_codex_registry(memories))
    assert [(s.target, s.name, s.session_id, s.cwd, s.status) for s in found] == [
        ("codex", "m5-codex", "main-thread", "/work/repo", "alive")
    ]
    assert resolve(found, "m5-codex", "codex").process.pgid == 300


def test_a_codex_memory_helper_without_a_main_thread_record_lists_as_itself(tmp_path, monkeypatch):
    from scripts.terminate_agent import sessions

    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))
    memories = tmp_path / "codex" / "memories"
    registry = _codex_registry(memories)
    del registry["main-thread"]
    item = process(300, comm="codex", argv=("/bin/codex",))
    with patch("scripts.terminate_agent.processes", return_value={300: item}):
        found = sessions(tmp_path / "proc", registry=registry)
    assert [(s.session_id, s.cwd) for s in found] == [("memory-helper", str(memories))]


def test_a_registered_codex_main_thread_lists_from_its_own_record(tmp_path, monkeypatch):
    from scripts.terminate_agent import sessions

    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))
    registry = _codex_registry(tmp_path / "codex" / "memories")
    del registry["memory-helper"]
    registry["main-thread"]["status"] = "alive"
    item = process(300, comm="codex", argv=("/bin/codex",))
    with patch("scripts.terminate_agent.processes", return_value={300: item}):
        found = sessions(tmp_path / "proc", registry=registry)
    assert [(s.session_id, s.cwd) for s in found] == [("main-thread", "/work/repo")]


def test_claude_sessions_list_from_their_own_records(tmp_path, monkeypatch):
    from scripts.terminate_agent import sessions

    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))
    item = process(400, argv=("claude", "--name", "engineer"))
    registry = {
        "old": {"status": "superseded", "pid": 400, "cwd": "/old", "started_at": "2026-10-05T03:00:00Z"},
        "uuid-1": {"status": "alive", "pid": 400, "cwd": "/repo", "started_at": "2026-10-05T04:00:00Z"},
    }
    with patch("scripts.terminate_agent.processes", return_value={400: item}):
        found = sessions(tmp_path / "proc", registry=registry)
    assert [(s.target, s.name, s.session_id, s.cwd, s.status) for s in found] == [
        ("claude", "engineer", "uuid-1", "/repo", "alive")
    ]


def test_a_record_from_another_process_namespace_never_claims_a_local_pid(tmp_path, monkeypatch):
    from scripts.terminate_agent import sessions

    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))
    item = process(400, argv=("claude", "--name", "engineer"))
    registry = {
        "remote": {"status": "alive", "pid": 400, "cwd": "/pod", "process_namespace": "boot-worker/pid:[1]"},
        "local": {"status": "alive", "pid": 400, "cwd": "/repo", "process_namespace": "boot-anton/pid:[1]"},
    }
    with patch("scripts.terminate_agent.processes", return_value={400: item}):
        here = sessions(tmp_path / "proc", registry=registry, namespace="boot-anton/pid:[1]")
        alone = sessions(tmp_path / "proc", registry={"remote": registry["remote"]}, namespace="boot-anton/pid:[1]")
    assert [(s.session_id, s.cwd, s.status) for s in here] == [("local", "/repo", "alive")]
    assert [(s.session_id, s.process.pid, s.status) for s in alone] == [("", 400, "unregistered")]
    with pytest.raises(ValueError, match="no live claude session exactly matches 'remote'"):
        resolve(alone, "remote", "claude")


def test_sessions_read_the_local_namespace_when_none_is_given(tmp_path, monkeypatch):
    from scripts.terminate_agent import sessions

    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))
    monkeypatch.setattr("scripts.swarm_v2.runtime.process.local_namespace", lambda: "boot-anton/pid:[1]")
    item = process(400, argv=("claude", "--name", "engineer"))
    registry = {"remote": {"status": "alive", "pid": 400, "cwd": "/pod", "process_namespace": "boot-worker/pid:[1]"}}
    with patch("scripts.terminate_agent.processes", return_value={400: item}):
        found = sessions(tmp_path / "proc", registry=registry)
    assert [(s.session_id, s.status) for s in found] == [("", "unregistered")]


def test_sessions_name_a_registered_session_from_its_record(monkeypatch):
    from scripts.terminate_agent import sessions

    table = {300: process(300, comm="claude", argv=("claude",))}
    monkeypatch.setattr("scripts.terminate_agent.processes", lambda proc=Path("/proc"): table)
    monkeypatch.setattr("scripts.terminate_agent.agent_environ", lambda pid, keys, proc=None: ("",))
    registry = {"uuid-9": {"status": "alive", "pid": 300, "cwd": "/repo", "name": "sw-master-1"}}
    assert [s.name for s in sessions(registry=registry)] == ["sw-master-1"]


@pytest.mark.parametrize("argv", [("claude", "--name", "old-master"), ("codex",)])
def test_a_renamed_session_lists_under_its_registered_name(monkeypatch, argv):
    from scripts.terminate_agent import sessions

    table = {300: process(300, comm=argv[0], argv=argv)}
    monkeypatch.setattr("scripts.terminate_agent.processes", lambda proc: table)
    monkeypatch.setattr("scripts.terminate_agent.agent_environ", lambda pid, keys, proc: ("old-master",))
    registry = {"uuid-9": {"status": "alive", "pid": 300, "cwd": "/repo", "name": "master@a1b2c3-0001"}}
    assert [s.name for s in sessions(registry=registry)] == ["master@a1b2c3-0001"]
