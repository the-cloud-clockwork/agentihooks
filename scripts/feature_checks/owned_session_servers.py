from __future__ import annotations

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
import ctypes, pathlib, socket, sys
ready, name = pathlib.Path(sys.argv[1]), sys.argv[2]
if name.startswith("codex"):
    ctypes.CDLL(None).prctl(15, b"codex", 0, 0, 0)
if name.startswith(("codex", "herdr")):
    listener = socket.socket(socket.AF_UNIX)
    listener.bind(str(ready.with_suffix(".sock")))
    listener.listen()
else:
    listener = socket.create_server(("127.0.0.1", 0))
    ready.with_suffix(".port").write_text(str(listener.getsockname()[1]))
ready.touch()
while True:
    with listener.accept()[0] as client:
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


def connected(root: Path, name: str, kind: str) -> socket.socket:
    if kind in UNIX_KINDS:
        client = socket.socket(socket.AF_UNIX)
        client.connect(str(root / f"{name}.sock"))
        return client
    return socket.create_connection(("127.0.0.1", int((root / f"{name}.port").read_text())), timeout=10)


def ended(root: Path, kind: str) -> bool:
    idle, busy = (plant(root, f"{kind}-{name}", kind, SERVER) for name in ("idle", "busy"))
    with connected(root, f"{kind}-busy", kind):
        first = {pid: row["reason"] for pid, row in swept(root, 0).items() if pid in (idle, busy)}
        if first != {idle: "owner gone, confirmation grace remains", busy: "client connected"}:
            return False
        swept(root, 1000)
        return (
            waited(lambda: not running(idle))
            and ("term", "owner gone and no client") in logged(root, idle)
            and running(busy)
            and logged(root, busy)[-1] == ("keep", "client connected")
        )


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

    def gone_after_a_sweep() -> bool:
        swept(root, next(hours))
        return not running(pid)

    gone = waited(gone_after_a_sweep)
    told = [action for action, why in logged(root, pid) if why == "owner gone and no client"]
    return gone and told[:1] == ["term"] and "kill" in told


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
