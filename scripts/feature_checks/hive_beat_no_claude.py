import json
import shutil
import subprocess
import time
from pathlib import Path

from scripts.hive import registry
from scripts.swarm import store
from scripts.swarm.commands import hive_id
from scripts.swarm.lab_start_check import CannotTell

PROC = Path("/proc")


def pod_service_pid() -> int:
    """The one process started as agentihooks hive run, 0 when none or several are."""
    from hooks import proc

    found = [
        process.pid
        for process in proc.processes(PROC).values()
        if process.argv[-2:] == ("hive", "run") and Path(*process.argv[-3:-2]).name == "agentihooks"
    ]
    return found[0] if len(found) == 1 else 0


def service_pid() -> int:
    if shutil.which("systemctl") is None:
        return pod_service_pid()
    try:
        result = subprocess.run(
            ["systemctl", "--user", "show", "agentihooks-hive.service", "--property=MainPID", "--value"],
            capture_output=True,
            text=True,
            timeout=5,
        )
        return int(result.stdout.strip()) if result.returncode == 0 else 0
    except (OSError, ValueError, subprocess.TimeoutExpired) as error:
        raise CannotTell("The installed user hive service cannot be read") from error


def descendants(pid: int) -> dict[int, str]:
    found: dict[int, str] = {}
    pending = [pid]
    seen = {pid}
    while pending:
        parent = pending.pop()
        try:
            threads = list((PROC / str(parent) / "task").iterdir())
        except FileNotFoundError:
            if parent == pid:
                raise
            continue
        for thread in threads:
            try:
                children = (thread / "children").read_text().split()
            except FileNotFoundError:
                continue
            for child in map(int, children):
                if child in seen:
                    continue
                seen.add(child)
                try:
                    found[child] = (PROC / str(child) / "comm").read_text().strip()
                except FileNotFoundError:
                    continue
                pending.append(child)
    return found


def completed_beat() -> int:
    row = registry.show(store.redis_client(), hive_id())
    if not row or not row.get("beat_at"):
        raise CannotTell("The installed hive has no completed heartbeat reading")
    return int(row["beat_at"])


def check() -> bool:
    pid = service_pid()
    if pid <= 0:
        raise CannotTell("The installed user hive service is not running on this machine")
    started = time.monotonic()
    beats: set[int] = set()
    first = completed_beat()
    reading_at = started
    elapsed = 0.0
    try:
        while elapsed <= 90:
            if any(name.lower() in {"claude", "claude.exe"} for name in descendants(pid).values()):
                return False
            now = time.monotonic()
            if now >= reading_at:
                if service_pid() != pid:
                    return False
                stamp = completed_beat()
                if stamp > first:
                    beats.add(stamp)
                reading_at = now + 1
            elapsed = now - started
            if elapsed >= 60 and len(beats) >= 3:
                print(json.dumps({"service_pid": pid, "seconds": elapsed, "completed_beats": len(beats), "claude": 0}))
                return True
            time.sleep(0.05)
    except OSError as error:
        raise CannotTell("The installed hive process tree cannot be read") from error
    return False


if __name__ == "__main__":
    raise SystemExit(0 if check() else 1)
