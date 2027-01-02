from __future__ import annotations

import os
import socket
import subprocess
import sys
import tempfile
from itertools import count
from pathlib import Path

from scripts import owned_exec
from scripts.feature_checks.owned_leftover import ROOT, drained, logged, plant, running, swept, waited

UNIX_KINDS = ("codex-app-server", "herdr-session")
CHECKED = ("tool-server", "codex-app-server")
SERVER = """
import ctypes, os, pathlib, socket, sys
ready, name = pathlib.Path(sys.argv[1]), sys.argv[2]
if name.startswith("codex"):
    ctypes.CDLL(None).prctl(15, b"codex", 0, 0, 0)
if name.startswith(("codex", "herdr")):
    listener = socket.socket(socket.AF_UNIX)
    folder = os.open(ready.parent, os.O_DIRECTORY)
    listener.bind(f"/proc/{os.getpid()}/fd/{folder}/{ready.stem}.sock")
    os.close(folder)
    listener.listen()
else:
    listener = socket.create_server(("127.0.0.1", 0))
    ready.with_suffix(".port").write_text(str(listener.getsockname()[1]))
ready.touch()
while True:
    with listener.accept()[0] as client:
        client.sendall(b"\\x00")
        client.recv(1)
"""


HUNG = """
import pathlib, signal, socket, subprocess, sys, time
signal.signal(signal.SIGTERM, signal.SIG_IGN)
pair = socket.socketpair()
below = subprocess.Popen(["cat"], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
pathlib.Path(sys.argv[1]).touch()
time.sleep(120)
"""


def reached(root: Path, name: str) -> socket.socket:
    client = socket.socket(socket.AF_UNIX)
    folder = os.open(root, os.O_DIRECTORY)
    try:
        client.settimeout(10)
        client.connect(f"/proc/self/fd/{folder}/{name}.sock")
        return client
    except BaseException:
        client.close()
        raise
    finally:
        os.close(folder)


def connected(root: Path, name: str, kind: str) -> socket.socket:
    if kind in UNIX_KINDS:
        client = reached(root, name)
    else:
        client = socket.create_connection(("127.0.0.1", int((root / f"{name}.port").read_text())), timeout=10)
    try:
        if client.recv(1) != b"\x00":
            raise RuntimeError("the planted server did not acknowledge its accepted client")
        return client
    except BaseException:
        client.close()
        raise


def ended(root: Path, kind: str) -> bool:
    idle, busy = (plant(root, f"{kind}-{name}", kind, SERVER) for name in ("idle", "busy"))
    with connected(root, f"{kind}-busy", kind):
        first = {pid: row["reason"] for pid, row in swept(root, 0).items() if pid in (idle, busy)}
        expected = {idle: "owner gone, confirmation grace remains", busy: "client connected"}
        if first != expected:
            print(f"{kind} first sweep: expected {expected!r}, observed {first!r}", file=sys.stderr)
            return False
        second = swept(root, 1000)
        gone = waited(lambda: not running(idle))
        idle_log, busy_log = logged(root, idle), logged(root, busy)
        kept = running(busy)
        passed = (
            gone
            and ("term", "owner gone and no client") in idle_log
            and kept
            and busy_log[-1] == ("keep", "client connected")
        )
        if not passed:
            print(
                f"{kind} second sweep: idle gone={gone}, busy running={kept}, "
                f"observed={second!r}, idle log={idle_log!r}, busy log={busy_log!r}",
                file=sys.stderr,
            )
        return passed


def hang(root: Path) -> None:
    ready = root / "hung.ready"
    argv, env = owned_exec.command((sys.executable, "-c", HUNG, str(ready)), kind="serena-server", home=root)
    process = subprocess.Popen(
        argv,
        env=env,
        cwd=ROOT,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    (root / "hung.pid").write_text(str(process.pid))
    if not waited(ready.exists):
        raise RuntimeError("the planted search server did not start")


def hung_ended(root: Path) -> bool:
    code = "import sys; from pathlib import Path; from scripts.feature_checks.owned_session_servers import hang"
    router = [sys.executable, "-c", f"{code}; hang(Path(sys.argv[1]))", str(root)]
    subprocess.run(router, cwd=ROOT, check=True, capture_output=True, timeout=30)
    pid = int((root / "hung.pid").read_text())
    hours = count(0, 3600)
    looks: list[str] = []

    def gone_after_a_sweep() -> bool:
        looks.append(repr(swept(root, next(hours))))
        return not running(pid)

    gone = waited(gone_after_a_sweep)
    events = logged(root, pid)
    told = [action for action, why in events if why == "owner gone and no client"]
    passed = gone and told[:1] == ["term"] and "kill" in told
    if not passed:
        print(f"hung server: gone={gone}, sweeps={looks!r}, log={events!r}", file=sys.stderr)
    return passed


def probe(kinds: tuple[str, ...] = CHECKED) -> bool:
    with tempfile.TemporaryDirectory() as folder:
        try:
            return all(ended(Path(folder), kind) for kind in kinds)
        finally:
            drained(Path(folder))


def registered() -> bool:
    with tempfile.TemporaryDirectory() as folder:
        try:
            return probe() and hung_ended(Path(folder))
        finally:
            drained(Path(folder))
