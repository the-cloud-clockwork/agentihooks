from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Iterable
from dataclasses import replace
from pathlib import Path
from typing import Any

from hooks.lifecycle import owned, owned_unix
from hooks.lifecycle.liveness import take_snapshot
from hooks.lifecycle.owned_records import record_process
from hooks.proc import find

ROOT = Path(__file__).resolve().parents[2]
KIND = "hook-helper"
SECONDS = 10
WORKER = """
import pathlib, signal, sys, time
if sys.argv[2] == "stubborn":
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
pathlib.Path(sys.argv[1]).touch()
time.sleep(120)
"""


def waited(done: Callable[[], bool]) -> bool:
    deadline = time.monotonic() + SECONDS
    while not done():
        if time.monotonic() > deadline:
            return False
        time.sleep(0.02)
    return True


def start(root: Path, name: str, kind: str = KIND, worker: str = WORKER) -> int:
    ready = root / f"{name}.ready"
    process = subprocess.Popen(
        [sys.executable, "-c", worker, str(ready), name],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    record_process(kind, process.pid, owner_pid=os.getpid(), home=root)
    (root / f"{name}.pid").write_text(str(process.pid))
    if not waited(ready.exists):
        raise RuntimeError("the planted process did not start")
    return process.pid


def plant(root: Path, name: str, kind: str = KIND, worker: str = WORKER) -> int:
    code = "import sys; from pathlib import Path; from scripts.feature_checks.owned_leftover import start"
    subprocess.run(
        [sys.executable, "-c", f"{code}; start(Path(sys.argv[1]), *sys.argv[2:])", str(root), name, kind, worker],
        cwd=ROOT,
        check=True,
        capture_output=True,
        timeout=3 * SECONDS,
    )
    return int((root / f"{name}.pid").read_text())


def running(pid: int) -> bool:
    row = find(pid, Path("/proc"))
    return row is not None and row.state != "Z"


def readable(view: Path, pids: Iterable[int]) -> Path:
    """Fill view with the processes whose descriptors the kernel shows this check. A CI lab worker runs several test
    runs at once under one user, and their hidden processes would answer for the planted ones too."""
    (view / "sys").symlink_to("/proc/sys")
    for pid in pids:
        process = Path("/proc") / str(pid)
        try:
            owned_unix.descriptor_links(process / "fd")
        except PermissionError:
            continue
        except OSError:
            pass
        (view / str(pid)).symlink_to(process)
    return view


def swept(root: Path, later: float) -> dict[int, dict[str, Any]]:
    snap = take_snapshot()
    with tempfile.TemporaryDirectory() as folder:
        view = readable(Path(folder), snap.table)
        table = {pid: process for pid, process in snap.table.items() if (view / str(pid)).is_symlink()}
        seen = replace(snap, uptime=snap.uptime + later, table=table)
        report = owned.sweep_owned(seen, root, act=True, proc=view)
    return {row["identity"]["pid"]: row for row in report["records"]}


def logged(root: Path, pid: int) -> list[tuple[str, str]]:
    entries = [json.loads(line) for line in (root / "gc-owned.jsonl").read_text().splitlines()]
    return [
        (row["action"], row["reason"])
        for entry in entries
        for row in entry.get("records", [])
        if row["identity"]["pid"] == pid
    ]


def ended(root: Path) -> bool:
    obeys, stubborn, twin = plant(root, "obeys"), plant(root, "stubborn"), start(root, "twin")
    first = swept(root, 0)
    if any(first[pid]["action"] != "keep" for pid in (obeys, stubborn, twin)):
        return False
    swept(root, 1000)
    if not waited(lambda: not running(obeys)) or not running(stubborn):
        return False
    swept(root, 2000)
    if not waited(lambda: not running(stubborn)):
        return False
    last = swept(root, 3000)
    why = "owner gone and no client"
    return (
        running(twin)
        and last[twin]["reason"] == "owner alive"
        and ("term", why) in logged(root, obeys)
        and [row for row in logged(root, stubborn) if row[1] == why] == [("term", why), ("kill", why)]
        and [record["identity"]["pid"] for record in owned.read_records(root)] == [twin]
    )


def drained(root: Path) -> None:
    planted = {record["id"]: record["identity"] for record in owned.read_records(root) if record.get("identity")}
    for target in planted.values():
        try:
            handle = os.pidfd_open(target["pid"])
        except ProcessLookupError:
            continue
        try:
            row = find(target["pid"], Path("/proc"))
            if row is not None and row.start_time == target["start_time"]:
                signal.pidfd_send_signal(handle, signal.SIGKILL)
                os.waitpid(target["pid"], 0)
        except (ChildProcessError, ProcessLookupError):
            continue
        finally:
            os.close(handle)


def probe() -> bool:
    with tempfile.TemporaryDirectory() as folder:
        try:
            return ended(Path(folder))
        finally:
            drained(Path(folder))
