"""The agents running on this machine, told over OpenTelemetry: one gauge per agent process under the class of the agent,
1 at every pass while the process runs and 0 once after it ended.

One sender serves a session list. A hive daemon sends from a thread of its own. On a machine without one the hooks start a
detached helper, which leaves when a hive daemon beats and a minute after the last agent ended. A machine that is switched
off just stops sending, so a reader drops every agent it has not heard from for five minutes."""

import os
import subprocess
import sys
import time
from collections.abc import Mapping
from pathlib import Path
from typing import IO, Any, cast

from hooks import config
from hooks.common import log
from hooks.compat import fcntl
from hooks.context import agent_class, broadcast
from hooks.observability import otel, presence
from hooks.observability.signals import safe_name
from hooks.proc import folder
from scripts import owned_launches

RUNNING = "agentihooks.agent.running"
PASS_S = 10
IDLE_S = 60
RETRY_S = 60
LOCK = "agents-running.lock"
COMMAND = (sys.executable, "-P", "-m", "hooks.observability.agent_count")
FAILURES = (OSError, ValueError, KeyError, TypeError, AttributeError, RuntimeError, ImportError)
ROOT = Path(__file__).resolve().parents[2]
KEPT = (
    "HOME",
    "PATH",
    "AGENTIHOOKS_HOME",
    "AGENTIHOOKS_HIVE_ID",
    "AGENTIHOOKS_OTLP_ENDPOINT",
    "AGENTIHOOKS_OTLP_PROTOCOL",
    "BROADCAST_FILE",
    "OTEL_EXPORTER_OTLP_ENDPOINT",
    "OTEL_EXPORTER_OTLP_PROTOCOL",
    "OTEL_HOOKS_ENABLED",
    "OTEL_HOOKS_SERVICE_NAME",
    "OTEL_RESOURCE_ATTRIBUTES",
    "SWARM_HIVE_ID",
)


def _class(info: Mapping[str, object], name: str, lane: str) -> str:
    """The class of a running agent: the master or slave seat it holds now, else what its session start recorded. A
    session without that record is told by its lane, its name or the folder its process was started in."""
    from scripts.swarm import naming

    recorded = str(info.get(agent_class.KEY) or "")
    if recorded and lane not in agent_class.SEATS:
        return recorded
    named = cast("naming.AgentName | None", cast("Any", naming).parse(name))
    seat = lane or (str(named.lane) if named else "")
    if seat:
        return agent_class.of_agent(seat, "")
    pid = info.get("pid")
    started_in = folder(pid) if isinstance(pid, int) else ""
    return agent_class.of_session({}, started_in or str(info.get("cwd") or ""))


def _labels(session: str, info: Mapping[str, object]) -> dict[str, str]:
    """What the gauge of one agent carries. Its last hook event names the seat, which changes while a session runs."""
    record = presence.read_record(presence.seen_dir() / f"{safe_name(session)}.json")
    seen = record.get("attributes")
    seat = cast("dict[str, object]", seen) if isinstance(seen, dict) else {}
    name = str(seat.get("agent") or info.get("name") or "")
    return {
        agent_class.KEY: _class(info, name, str(seat.get("lane") or "")),
        "session.id": session,
        "agent": name,
        "swarm": str(seat.get("swarm") or ""),
        "hive": presence.hive_id(os.environ),
        "harness": str(seat.get("harness") or info.get("harness") or ""),
    }


class Sender:
    """Sends the running agents and remembers them, so the end of each is told once."""

    def __init__(self) -> None:
        self.sent: dict[str, dict[str, str]] = {}

    def send(self) -> int:
        """One pass; returns how many agents run. A pass that saw one start or end is exported at once."""
        running = {session: _labels(session, info) for session, info in broadcast.running_agents().items()}
        for session in self.sent.keys() - running.keys():
            otel.record_gauge(RUNNING, 0, self.sent[session], correlated=False)
        for labels in running.values():
            otel.record_gauge(RUNNING, 1, labels, correlated=False)
        if running.keys() != self.sent.keys():
            otel.flush_soon()
        self.sent = running
        return len(running)


def lock_path() -> Path:
    """The lock the one sender of this session list holds, beside the list; it keeps when a helper was last started."""
    return Path(config.BROADCAST_FILE).with_name(LOCK)


def _claim() -> IO[str] | None:
    """The lock of this session list, held for as long as the returned file is open; None while another process holds
    it."""
    path = lock_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    lock = path.open("a")
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        lock.close()
        return None
    return lock


class Turn:
    """The sender of a hive daemon. Each call is one pass, which sends once no other process does for this session list
    and tells nothing when it fails, so no agent is reported as ended by a list that could not be read."""

    def __init__(self) -> None:
        self.sender = Sender()
        self.lock: IO[str] | None = None

    def __call__(self) -> None:
        try:
            if self.lock is None:
                self.lock = _claim()
            if self.lock is not None:
                self.sender.send()
        except FAILURES as error:
            log("running agents not sent", {"error": str(error)})


def _started_lately() -> bool:
    """Whether a helper was started within RETRY_S, so one that cannot run is not started again at every hook event."""
    try:
        return time.time() - float(lock_path().read_text()) < RETRY_S
    except (FileNotFoundError, ValueError):
        return False


def ensure() -> None:
    """Start a helper when agents run here, a collector is set and nobody sends for this session list; never raises. The
    helper inherits the held lock, so no other hook starts a second one."""
    collector = config.OTEL_HOOKS_ENABLED and bool(cast("Any", config).hook_collector(os.environ)[0])
    if sys.platform == "win32" or not collector or presence.daemon_live(time.time()):
        return
    try:
        if _started_lately() or (lock := _claim()) is None:
            return
        with lock:
            if not broadcast.running_agents():
                return
            lock_path().write_text(str(time.time()))
            kept = {name: value for name, value in os.environ.items() if name in KEPT}
            owned_launches.recorded(
                "hook-helper",
                lambda: subprocess.Popen(
                    COMMAND,
                    cwd=str(lock_path().parent),
                    env={**kept, "PYTHONPATH": str(ROOT)},
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    start_new_session=True,
                    pass_fds=(lock.fileno(),),
                ),
                lock_path().parent,
            )
    except FAILURES as error:
        log("running agents helper not started", {"error": str(error)})


def main() -> None:
    """The helper of a machine without a hive daemon: it ends when a daemon beats or no agent ran for IDLE_S."""
    sender, busy = Sender(), time.monotonic()
    while time.monotonic() - busy <= IDLE_S and not presence.daemon_live(time.time()):
        try:
            busy = time.monotonic() if sender.send() else busy
        except FAILURES as error:
            log("running agents not sent", {"error": str(error)})
        time.sleep(PASS_S)


if __name__ == "__main__":
    main()
