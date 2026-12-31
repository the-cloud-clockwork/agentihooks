"""`python -m scripts.codex_session attach`: a native Codex terminal viewing an execution's recorded thread."""

import argparse
import subprocess
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from scripts import owned_exec
from scripts.codex_session.binding import CONNECTED, EXITED, FAILED, BindingStore, TransportRecord

if TYPE_CHECKING:
    from scripts.herdr_host import Placement
    from scripts.herdr_panes import PaneRecord
    from scripts.swarm.store import AgentRecord, RedisStore

READY_TIMEOUT_S = 120.0
POLL_S = 0.5
RESUME_RETRY_BUDGET_S = 30.0
MAX_TRIES = 10_000
WATCH_S = 5.0
STOP_S = 5.0
ENDED = "the execution's app-server {}; there is no thread to attach"
NOT_READY = "the execution has no connected thread after {:g} seconds"
NO_ATTACH = "{} runs no app-server a native terminal can attach to"
NO_THREAD = "{} has no connected thread to reopen"
LOCAL = "local"
LAUNCHING_HARNESSES = ("codex", "")
ADMITTED = "starting"
Read = Callable[[], TransportRecord | None]
Run = Callable[[list[str]], int]
Open = Callable[[str, list[str]], "Placement"]


class AttachError(RuntimeError):
    pass


class ViewerProcess(Protocol):
    def poll(self) -> int | None: ...

    def wait(self, timeout: float | None = None) -> int: ...

    def terminate(self) -> None: ...

    def kill(self) -> None: ...


def viewer_argv(codex_bin: str, record: TransportRecord) -> list[str]:
    return [
        codex_bin,
        "-c",
        "check_for_update_on_startup=false",
        "resume",
        "--remote",
        record.endpoint_ref,
        record.thread_id,
    ]


def attachable(record: TransportRecord | None) -> bool:
    return record is not None and record.state == CONNECTED and bool(record.thread_id)


def wait_attachable(
    read: Read,
    timeout: float,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> TransportRecord:
    deadline = clock() + timeout
    while True:
        record = read()
        if attachable(record):
            return record
        if record is not None and record.state in (FAILED, EXITED):
            raise AttachError(ENDED.format(record.state))
        if clock() >= deadline:
            raise AttachError(NOT_READY.format(timeout))
        sleep(POLL_S)


def session_ready(record: TransportRecord) -> bool:
    from scripts.codex_session import protocol

    try:
        connection, _ = protocol.connect(record.endpoint_ref.removeprefix("unix://"), 1.0)
        try:
            thread = (
                connection.request("thread/read", {"threadId": record.thread_id, "includeTurns": False}).get("thread")
                or {}
            )
            path = thread.get("path")
            return isinstance(path, str) and bool(path) and Path(path).is_file()
        finally:
            connection.close()
    except (OSError, TimeoutError, protocol.ProtocolError):
        return False


def attach(
    read: Read,
    run: Run,
    codex_bin: str,
    timeout: float,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
    ready: Callable[[TransportRecord], bool] | None = None,
) -> int:
    startup_deadline = clock() + timeout
    while True:
        record = wait_attachable(read, max(0.0, startup_deadline - clock()), clock, sleep)
        if ready is None or ready(record):
            break
        if clock() >= startup_deadline:
            raise AttachError("the thread's session file was not persisted before the attach deadline")
        sleep(min(POLL_S, startup_deadline - clock()))
    deadline = clock() + RESUME_RETRY_BUDGET_S
    code = 0
    for _ in range(MAX_TRIES):
        code = run(viewer_argv(codex_bin, record))
        if code == 0 or clock() >= deadline:
            return code
        sleep(min(POLL_S, deadline - clock()))
        record = wait_attachable(read, max(0.0, deadline - clock()), clock, sleep)
    return code


def server_ended(read: Read) -> bool:
    """True once the execution lost its seat or its app-server is gone; an unreadable store keeps the viewer."""
    from scripts.swarm.live_binding import server_alive

    try:
        record = read()
    except Exception:
        return False
    return record is None or server_alive(record) is False


def spawn_viewer(command: list[str]) -> ViewerProcess:
    argv, environment = owned_exec.command(command, kind="codex-attach", stdio=False)
    return subprocess.Popen(argv, env=environment)


def watched(
    command: list[str],
    read: Read,
    popen: Callable[[list[str]], ViewerProcess] = spawn_viewer,
    sleep: Callable[[float], None] = time.sleep,
) -> int:
    """Run the viewer until it closes, or end it once its app-server is gone: Codex keeps a dead reconnect open."""
    viewer = popen(command)
    while viewer.poll() is None:
        if server_ended(read):
            viewer.terminate()
            try:
                viewer.wait(timeout=STOP_S)
            except subprocess.TimeoutExpired:
                viewer.kill()
                viewer.wait()
            break
        sleep(WATCH_S)
    return viewer.wait()


def recorded(slug: str, name: str) -> Read:
    from scripts.swarm import capabilities, live_binding
    from scripts.swarm.store import connect

    store = connect()

    def read() -> TransportRecord | None:
        agent = next((agent for agent in store.agents(slug) if agent.name == name), None)
        if agent is None or (not agent.execution_id and agent.harness in LAUNCHING_HARNESSES):
            return None
        if agent.state == ADMITTED and not agent.harness:
            return None
        if not capabilities.of_agent(agent).native_terminal_attach:
            raise AttachError(NO_ATTACH.format(name))
        return live_binding.transport(store, agent)

    return read


def reopenable(store: "RedisStore", slug: str, execution_id: str) -> "AgentRecord | None":
    from scripts.swarm import capabilities

    agent = next((agent for agent in store.agents(slug) if agent.execution_id == execution_id), None)
    if agent is None or agent.runtime_backend != LOCAL or not capabilities.of_agent(agent).native_terminal_attach:
        return None
    return agent


def launch_records(name: str, environ: dict[str, str]) -> list["PaneRecord"]:
    from scripts import herdr_panes
    from scripts.swarm import naming

    return [
        r
        for r in herdr_panes.load(environ)
        if r.kind == "init-agent" and naming.plain(r.owner_session) == naming.plain(name)
    ]


def recorded_terminals(name: str, viewers: dict[str, str], environ: dict[str, str]) -> dict[str, str]:
    """herdr reuses pane ids, so a pane is the agent's only on its recorded terminal."""
    launched = {r.pane_id: r.terminal_id for r in launch_records(name, environ)}
    return {pane: terminal for pane, terminal in {**launched, **viewers}.items() if terminal}


def reopen(
    store: "RedisStore",
    slug: str,
    agent: "AgentRecord",
    open_viewer: Open,
    codex_bin: str,
    close_earlier: Callable[[str], None] = lambda pane: None,
) -> dict[str, Any]:
    from scripts.swarm import live_binding

    record = live_binding.transport(store, agent)
    if not attachable(record):
        raise AttachError(NO_THREAD.format(agent.name))
    placed = open_viewer(agent.name, viewer_argv(codex_bin, record))
    store.execution_registry.set_pane(slug, agent.execution_id, placed.pane_id)
    if agent.pane_id and agent.pane_id != placed.pane_id:
        close_earlier(agent.pane_id)
    return {"agent": agent.name, "thread": record.thread_id, "pane": placed.pane_id}


def local_terminal(store: "RedisStore", slug: str, execution_id: str, environ: dict[str, str]) -> dict[str, Any] | None:
    from scripts import herdr_host
    from scripts.swarm import naming

    agent = reopenable(store, slug, execution_id)
    if agent is None:
        return None
    config = store.config(slug)
    workspace = naming.space(config.repo, config.code, config.slug)
    bindings = BindingStore(store)

    def open_viewer(title: str, argv: list[str]) -> "Placement":
        command = [sys.executable, "-m", "scripts.codex_session", "attach", "--slug", slug, "--agent", agent.name]
        placed = herdr_host.open_command(Path(config.repo), title, command, workspace, environ)
        bindings.add_viewer(slug, execution_id, placed.pane_id, placed.terminal_id)
        return placed

    def close_earlier(pane_id: str) -> None:
        terminal = recorded_terminals(agent.name, bindings.viewers(slug, execution_id), environ).get(pane_id)
        listed = {p["pane_id"]: p.get("terminal_id") for p in herdr_host._cli(["pane", "list"], environ)["panes"]}
        if terminal and listed.get(pane_id) == terminal:
            herdr_host._cli(["pane", "close", pane_id], environ)
            bindings.forget_viewers(slug, [pane_id])

    return reopen(store, slug, agent, open_viewer, "codex", close_earlier)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m scripts.codex_session attach")
    parser.add_argument("--slug", required=True)
    parser.add_argument("--agent", required=True)
    parser.add_argument("--codex-bin", default="codex")
    parser.add_argument("--timeout", type=float, default=READY_TIMEOUT_S)
    return parser


def main(argv: list[str], read: Read | None = None, run: Run | None = None) -> int:
    args = _parser().parse_args(argv)
    try:
        current = read or recorded(args.slug, args.agent)
        return attach(
            current,
            run or (lambda command: watched(command, current, spawn_viewer, time.sleep)),
            args.codex_bin,
            args.timeout,
            ready=session_ready,
        )
    except AttachError as exc:
        print(f"agentihooks codex-session: {exc}", file=sys.stderr)
        return 3
