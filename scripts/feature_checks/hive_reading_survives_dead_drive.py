import errno
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import MagicMock, patch

from scripts.hive import admission, headroom


def reading(failure: str) -> dict[str, Any] | None:
    with TemporaryDirectory() as folder:
        root = Path(folder)
        windows = root / "windows"
        windows.mkdir()
        home = root / "worktrees"
        home.mkdir()
        proc = root / "proc"
        proc.mkdir()
        (proc / "loadavg").write_text("0.1 0.1 0.1 1/100 1\n")
        (proc / "meminfo").write_text(
            "MemTotal: 131072000 kB\nMemAvailable: 100000000 kB\nSwapTotal: 0 kB\nSwapFree: 0 kB\n"
        )
        original_stat = Path.stat

        def stat(path: Path, *args: Any, **kwargs: Any) -> os.stat_result:
            if path == windows and failure == "stat":
                raise OSError(errno.EIO, "unreadable optional disk")
            return original_stat(path, *args, **kwargs)

        def disk_usage(path: str | Path) -> Any:
            if Path(path) == windows and failure == "usage":
                raise OSError(errno.EIO, "unreadable optional disk")
            return MagicMock(free=100 * 2**30)

        def shared(_redis: Any, _hive: str, measured: dict[str, Any], _now: int, **kwargs: Any) -> dict[str, Any]:
            return measured

        processes = {"claude": {pid: "" for pid in range(8)}, "codex": {pid: "" for pid in range(8, 14)}}
        sessions = {"claude": [""] * 8, "codex": [""] * 6}
        store = MagicMock()
        with (
            patch.dict(
                os.environ, {"WORKTREE_ROOT": str(home), "WT_MIN_FREE_GB": "50", "AGENTIHOOKS_HIVE_AGENT_CPU": "1"}
            ),
            patch.object(headroom, "WINDOWS", windows),
            patch.object(Path, "stat", stat),
            patch.object(headroom.shutil, "disk_usage", disk_usage),
            patch.object(headroom.os, "cpu_count", return_value=64),
            patch.object(headroom, "_pod", return_value={}),
            patch.object(headroom, "_reservation", return_value={}),
            patch.object(headroom, "_sessions", return_value=sessions),
            patch.object(headroom.TABLE, "read", return_value=processes),
            patch.object(headroom, "earlier", return_value=None),
            patch.object(headroom, "shared", shared),
        ):
            headroom.publish(store, root.name, 100_000, proc)
        if store.set.call_count != 1:
            return None
        measured: dict[str, Any] = json.loads(store.set.call_args.args[1])
        measured["optional_disk_named"] = measured.get("unreadable_disks") == [str(windows)]
        return measured


@patch.dict(os.environ, {"AGENTIHOOKS_HIVE_AGENT_CPU": "1"})
def holds() -> bool:
    for failure in ("stat", "usage"):
        measured = reading(failure)
        if measured is None:
            return False
        if (
            measured.get("agents") != {"claude": 8, "codex": 6}
            or measured.get("sessions") != {"claude": [""] * 8, "codex": [""] * 6}
            or measured.get("disk_free_gb") != 100
            or not measured["optional_disk_named"]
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
