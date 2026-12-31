import builtins
import errno
import io
import json
import os
import shutil
from collections.abc import Callable, Generator
from contextlib import ExitStack, contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, cast
from unittest.mock import MagicMock, patch

from scripts.hive import admission, headroom


@contextmanager
def windows_reads() -> Generator[list[str]]:
    attempted: list[str] = []

    def guarded(original: Callable[..., Any]) -> Callable[..., Any]:
        def call(path: Any, *args: Any, **kwargs: Any) -> Any:
            if isinstance(path, (str, bytes, os.PathLike)):
                name = os.fsdecode(cast(str | bytes | os.PathLike[str] | os.PathLike[bytes], path))
                parts = Path(name).parts
                if len(parts) >= 3 and parts[:2] == ("/", "mnt") and len(parts[2]) == 1 and parts[2].isalpha():
                    attempted.append(name)
                    raise OSError(errno.EIO, "Windows access forbidden", name)
            return original(path, *args, **kwargs)

        return call

    with ExitStack() as stack:
        for owner, names in (
            (os, ("stat", "lstat", "statvfs", "open", "scandir", "access", "listdir", "readlink")),
            (builtins, ("open",)),
            (io, ("open",)),
            (shutil, ("disk_usage",)),
        ):
            for name in names:
                if hasattr(owner, name):
                    stack.enter_context(patch.object(owner, name, guarded(getattr(owner, name))))
        yield attempted


def reading() -> dict[str, Any] | None:
    with TemporaryDirectory() as folder:
        root = Path(folder)
        home = root / "worktrees"
        home.mkdir()
        proc = root / "proc"
        proc.mkdir()
        (proc / "loadavg").write_text("0.1 0.1 0.1 1/100 1\n")
        (proc / "meminfo").write_text(
            "MemTotal: 131072000 kB\nMemAvailable: 100000000 kB\nSwapTotal: 0 kB\nSwapFree: 0 kB\n"
        )

        def shared(_redis: Any, _hive: str, measured: dict[str, Any], _now: int, **kwargs: Any) -> dict[str, Any]:
            return measured

        processes = {"claude": {pid: "" for pid in range(8)}, "codex": {pid: "" for pid in range(8, 14)}}
        sessions = {"claude": [""] * 8, "codex": [""] * 6}
        store = MagicMock()
        with (
            patch.dict(
                os.environ, {"WORKTREE_ROOT": str(home), "WT_MIN_FREE_GB": "50", "AGENTIHOOKS_HIVE_AGENT_CPU": "1"}
            ),
            patch.object(headroom.shutil, "disk_usage", return_value=MagicMock(free=100 * 2**30)),
            patch.object(headroom.os, "cpu_count", return_value=64),
            patch.object(headroom, "_pod", return_value={}),
            patch.object(headroom, "_reservation", return_value={}),
            patch.object(headroom, "_sessions", return_value=sessions),
            patch.object(headroom.TABLE, "read", return_value=processes),
            patch.object(headroom, "earlier", return_value=None),
            patch.object(headroom, "shared", shared),
            windows_reads() as attempted,
        ):
            headroom.publish(store, root.name, 100_000, proc)
        if attempted or store.set.call_count != 1:
            return None
        measured: dict[str, Any] = json.loads(store.set.call_args.args[1])
        return measured


@patch.dict(os.environ, {"AGENTIHOOKS_HIVE_AGENT_CPU": "1"})
def holds() -> bool:
    measured = reading()
    if measured is None:
        return False
    if (
        measured.get("agents") != {"claude": 8, "codex": 6}
        or measured.get("sessions") != {"claude": [""] * 8, "codex": [""] * 6}
        or measured.get("disk_free_gb") != 100
        or "unreadable_disks" in measured
        or admission.front_door_room(measured).room <= 0
    ):
        return False
    if admission.front_door_room({**measured, "load5": 1000, "used_cpus": 1000}).reason != admission.CPU:
        return False
    if admission.front_door_room({**measured, "available_mb": 0}).reason != admission.RAM:
        return False
    if admission.front_door_room({**measured, "disk_free_gb": 1}).reason != admission.DISK:
        return False
    if admission.room(measured, swarm_running=15, swarm_max_agents=15).reason != admission.MAX_AGENTS:
        return False
    return True
