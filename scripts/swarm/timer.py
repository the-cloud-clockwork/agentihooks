"""The swarm user services and the scheduler cron that fires `agentihooks swarm tick`."""

import contextlib
import os
import shutil
import signal
import subprocess
import sys
import sysconfig
import time
from collections.abc import Callable, Mapping
from pathlib import Path

UNIT = "agentihooks-swarm"
WAKER = "agentihooks-inbox-waker"
DROPPED = ("agentihooks-alert-intake.service",)
PROBER = "agentihooks-quota-prober"
WAITS = "agentihooks-swarm-waits"
TICK_WATCH = "agentihooks-tick-watch"
SPOKE = "agentihooks-spoke"
SCHEDULER = "agentihooks-scheduler"
UNIT_DIR = Path.home() / ".config" / "systemd" / "user"
RETIRED = (f"{UNIT}.timer", f"{UNIT}.service")
SWARM_WORK = (f"{WAITS}.timer", f"{WAITS}.service", f"{TICK_WATCH}.service", f"{WAKER}.service")
DRAIN_S = 30
KILL_WAIT_S = 10
STOP_TIMEOUT_S = 120
CGROUP_FILE = Path("/proc/self/cgroup")
LOCKS_FILE = Path("/proc/locks")
CGROUP_ROOT = Path("/sys/fs/cgroup")


def units(binary: str) -> dict[str, str]:
    waker = (
        "[Unit]\nDescription=agentihooks inbox waker for Codex panes\n\n"
        "[Service]\nType=simple\nEnvironment=PYTHONUNBUFFERED=1\n"
        "Environment=PATH=%h/.local/bin:%h/.cargo/bin:/usr/local/bin:/usr/bin:/bin\n"
        "EnvironmentFile=-%h/.agentihooks/.env\n"
        f'ExecStart="{binary}" swarm waker\n'
        "Restart=always\nRestartSec=5\n\n"
        "[Install]\nWantedBy=default.target\n"
    )
    prober = (
        "[Unit]\nDescription=agentihooks quota prober for the ledger page refresh\n\n"
        "[Service]\nType=simple\nEnvironment=PYTHONUNBUFFERED=1\n"
        "Environment=PATH=%h/.local/bin:%h/.cargo/bin:/usr/local/bin:/usr/bin:/bin\n"
        "EnvironmentFile=-%h/.agentihooks/.env\n"
        f'ExecStart="{binary}" swarm prober\n'
        "Restart=always\nRestartSec=5\n\n"
        "[Install]\nWantedBy=default.target\n"
    )
    wait_service = (
        "[Unit]\nDescription=agentihooks swarm wait checks\n\n"
        "[Service]\nType=oneshot\n"
        "Environment=PATH=%h/.local/bin:%h/.cargo/bin:/usr/local/bin:/usr/bin:/bin\n"
        "EnvironmentFile=-%h/.agentihooks/.env\n"
        f'ExecStart="{binary}" swarm waits\n'
        "TimeoutStartSec=120\nKillMode=process\n"
    )
    wait_timer = (
        "[Unit]\nDescription=agentihooks swarm wait checks every fifteen seconds\n\n"
        "[Timer]\nOnBootSec=15s\nOnUnitActiveSec=15s\nAccuracySec=1s\n\n"
        "[Install]\nWantedBy=timers.target\n"
    )
    watch = (
        "[Unit]\nDescription=agentihooks stale tick watcher, apart from the tick it watches\n\n"
        "[Service]\nType=simple\nEnvironment=PYTHONUNBUFFERED=1\n"
        "Environment=PATH=%h/.local/bin:%h/.cargo/bin:/usr/local/bin:/usr/bin:/bin\n"
        "EnvironmentFile=-%h/.agentihooks/.env\n"
        f'ExecStart="{binary}" swarm tick-watch\n'
        "Restart=always\nRestartSec=5\nNotifyAccess=main\nWatchdogSec=600\n\n"
        "[Install]\nWantedBy=default.target\n"
    )
    scheduler = (
        "[Unit]\nDescription=agentihooks scheduler, apart from the units that start it\n\n"
        "[Service]\nType=simple\nEnvironment=PYTHONUNBUFFERED=1\n"
        "Environment=AGENTIHOOKS_SCHEDULER_UNIT=1\n"
        "Environment=PATH=%h/.local/bin:%h/.cargo/bin:/usr/local/bin:/usr/bin:/bin\n"
        "EnvironmentFile=-%h/.agentihooks/.env\n"
        f'ExecStart="{sys.executable}" -m scripts.scheduler.service supervise\n'
        "Restart=always\nRestartSec=5\nRestartPreventExitStatus=2 4\nKillMode=process\n\n"
        "[Install]\nWantedBy=default.target\n"
    )
    writer = (
        "[Unit]\nDescription=agentihooks warm ledger writer\n\n"
        "[Service]\nType=simple\nEnvironment=PYTHONUNBUFFERED=1\n"
        "Environment=PATH=%h/.local/bin:%h/.cargo/bin:/usr/local/bin:/usr/bin:/bin\n"
        "EnvironmentFile=-%h/.agentihooks/.env\n"
        "EnvironmentFile=-%h/.agentihooks/hive.env\n"
        "Environment=MALLOC_ARENA_MAX=2\n"
        f'ExecStart="{binary}" ledger writer serve\n'
        "Restart=always\nRestartSec=5\n\n"
        "[Install]\nWantedBy=default.target\n"
    )
    return {
        f"{SCHEDULER}.service": scheduler,
        f"{WAITS}.service": wait_service,
        f"{WAITS}.timer": wait_timer,
        f"{WAKER}.service": waker,
        f"{PROBER}.service": prober,
        f"{TICK_WATCH}.service": watch,
        "agentihooks-ledger-writer.service": writer,
    }


def _current(path, text):
    return path.is_file() and path.read_text() == text


def tick_units() -> dict[str, str]:
    """The fallback tick timer, run through the tick holder so a timed out or failed pass ends its whole group."""
    from scripts.swarm.scheduled_tick import UNIT_FLAG, UNIT_TIMEOUT_S

    service = (
        "[Unit]\nDescription=agentihooks swarm tick\n\n"
        "[Service]\nType=oneshot\n"
        "Environment=PATH=%h/.local/bin:%h/.cargo/bin:/usr/local/bin:/usr/bin:/bin\n"
        "EnvironmentFile=-%h/.agentihooks/.env\n"
        f'ExecStart="{sys.executable}" -m scripts.swarm.scheduled_tick {UNIT_FLAG}\n'
        f"TimeoutStartSec={UNIT_TIMEOUT_S}\nKillMode=process\n"
    )
    timer = (
        "[Unit]\nDescription=agentihooks swarm tick\n\n"
        "[Timer]\nOnBootSec=1min\nOnUnitActiveSec=60s\nAccuracySec=5s\n\n"
        "[Install]\nWantedBy=timers.target\n"
    )
    return {f"{UNIT}.service": service, f"{UNIT}.timer": timer}


def spoke_units(binary):
    spoke = (
        "[Unit]\nDescription=agentihooks workstation spoke for master work\n\n"
        "[Service]\nType=simple\nEnvironment=PYTHONUNBUFFERED=1\n"
        "Environment=PATH=%h/.local/bin:%h/.cargo/bin:/usr/local/bin:/usr/bin:/bin\n"
        "EnvironmentFile=-%h/.agentihooks/.env\n"
        f'ExecStart="{binary}" swarm spoke\n'
        "Restart=always\nRestartSec=5\n\n"
        "[Install]\nWantedBy=default.target\n"
    )
    return {f"{SPOKE}.service": spoke}


ENGINE = (*(name for name in units("") if name != "agentihooks-ledger-writer.service"), *tick_units(), *DROPPED)
SYSTEMCTL = {"capture_output": True, "text": True, "timeout": 30}
UNCHECKED = {**SYSTEMCTL, "check": False}
SPOKE_ENABLE = ["systemctl", "--user", "enable", "--now", f"{SPOKE}.service"]
RELOAD = ["systemctl", "--user", "daemon-reload"]


def _spoke_only(binary, unit_dir, run):
    unschedule()
    retired = [name for name in ENGINE if (unit_dir / name).exists()]
    for name in retired:
        run(["systemctl", "--user", "disable", "--now", name], **UNCHECKED)
        (unit_dir / name).unlink()
    stale = {name: text for name, text in spoke_units(binary).items() if not _current(unit_dir / name, text)}
    for name, text in stale.items():
        (unit_dir / name).write_text(text)
    if retired or stale:
        run(RELOAD, **UNCHECKED)
    return run(SPOKE_ENABLE, **SYSTEMCTL).returncode == 0


def hosts_work() -> bool:
    """True while a swarm in the store still needs this workstation's tick, and whenever the store cannot be read."""
    from scripts.swarm import scheduled_tick
    from scripts.swarm.store import SwarmError, connect, store_errors

    try:
        return scheduled_tick.hosts(connect())
    except (SwarmError, *store_errors()):
        return True


def _anton_only(unit_dir: Path, run: Callable[..., subprocess.CompletedProcess[str]]) -> bool:
    """Cancel the tick cron and retire the tick, waits, tick-watch and waker units, keeping the scheduler and prober."""
    unschedule()
    retiring = any((unit_dir / name).exists() for name in RETIRED)
    kept = retiring and not _retire(unit_dir, run)
    gone = [name for name in SWARM_WORK if (unit_dir / name).exists()]
    for name in gone:
        if name != f"{WAITS}.service":
            run(["systemctl", "--user", "disable", "--now", name], **UNCHECKED)
        (unit_dir / name).unlink()
    if gone or (retiring and not kept):
        run(RELOAD, **UNCHECKED)
    return not kept


def _services(names):
    return [name for name in names if name.endswith(".service") and name not in (f"{UNIT}.service", f"{WAITS}.service")]


def _left(run):
    shown = run(
        ["systemctl", "--user", "show", "-p", "ControlGroup", "-p", "TasksCurrent", f"{UNIT}.service"],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if shown.returncode:
        return "unknown"
    props = dict(line.partition("=")[::2] for line in shown.stdout.splitlines())
    return "0" if not props.get("ControlGroup") else props.get("TasksCurrent", "unknown")


def _drain(run):
    stop = ["systemctl", "--user", "stop", f"{UNIT}.service"]
    run(stop, capture_output=True, text=True, timeout=STOP_TIMEOUT_S, check=False)
    for name, wait_s in (("SIGTERM", DRAIN_S), ("SIGKILL", KILL_WAIT_S)):
        if _left(run) == "0":
            return ""
        kill = ["systemctl", "--user", "kill", "--kill-who=all", f"--signal={name}", f"{UNIT}.service"]
        run(kill, capture_output=True, text=True, timeout=30, check=False)
        deadline = time.monotonic() + wait_s
        while time.monotonic() < deadline:
            if _left(run) == "0":
                return ""
            time.sleep(1)
    left = _left(run)
    return "" if left == "0" else left


def _own_group():
    try:
        lines = CGROUP_FILE.read_text().splitlines()
    except OSError:
        return None
    for line in lines:
        _, controllers, path = line.split(":", 2)
        if path.endswith(f"/{UNIT}.service") and controllers in ("", "name=systemd"):
            return CGROUP_ROOT / ("systemd" if controllers else "") / path.lstrip("/") / "cgroup.procs"
    return None


def _others(procs):
    from scripts.swarm import tick_reaper

    pids = {int(pid) for pid in procs.read_text().split()}
    return {pid for pid in pids - tick_reaper.ancestors() if tick_reaper.alive(pid)}


def _drain_inside(procs):
    try:
        for number, wait_s in ((signal.SIGTERM, DRAIN_S), (signal.SIGKILL, KILL_WAIT_S)):
            for pid in _others(procs):
                with contextlib.suppress(ProcessLookupError):
                    os.kill(pid, number)
            deadline = time.monotonic() + wait_s
            while (left := _others(procs)) and time.monotonic() < deadline:
                time.sleep(1)
            if not left:
                return ""
    except OSError:
        return "unknown"
    return str(len(left))


def _retire(unit_dir, run):
    present = [unit_dir / name for name in RETIRED if (unit_dir / name).exists()]
    if not present:
        return False
    disable = ["systemctl", "--user", "disable", "--now", f"{UNIT}.timer"]
    if run(disable, capture_output=True, text=True, timeout=30, check=False).returncode:
        print(f"the {UNIT} timer could not be disabled; its unit files stay until a later pass", file=sys.stderr)
        return False
    procs = _own_group()
    if left := _drain_inside(procs) if procs else _drain(run):
        print(
            f"the {UNIT} service group did not empty ({left} processes left); its unit files stay until a later pass",
            file=sys.stderr,
        )
        return False
    for path in present:
        path.unlink()
    return True


def supervise():
    from scripts.scheduler.service import ensure_running

    return ensure_running(_scheduler_env())


def _scheduler_env() -> dict[str, str]:
    from scripts.swarm.store import child_environ

    return child_environ()


def _off_installed(held: Mapping[str, object]) -> str:
    from scripts.scheduler.service import build, packaged

    pid, root, installed = held["pid"], str(held.get("root") or ""), str(_roots()[1])
    if not root:
        return f"the scheduler supervisor {pid} left no record of the code it loaded"
    if Path(root).resolve() != Path(installed).resolve():
        return f"the scheduler supervisor {pid} runs {root}, not the installed {installed}"
    loaded, current = held.get("revision"), build(installed)
    if loaded != current and not (loaded and packaged(installed)):
        return f"the scheduler supervisor {pid} loaded revision {loaded}, not the installed revision {current}"
    return ""


def recycle() -> None:
    """Drain a supervisor off the installed code, only between swarm tick passes so a recycle never splits one."""
    from scripts.scheduler import service

    env = _scheduler_env()
    held = service.holder(env)
    if held is None or not (why := _off_installed(held)) or _ticking():
        return
    print(f"recycling the scheduler supervisor: {why}", file=sys.stderr)
    if not service.drain(held["pid"], env):
        print(
            f"the scheduler supervisor {held['pid']} still holds its lock; the next wait pass tries again",
            file=sys.stderr,
        )


def _ticking() -> bool:
    """True while a swarm tick pass holds the tick lock, read from the kernel lock table so the probe never takes it."""
    import re

    from scripts.scheduler.service import runtime_dir
    from scripts.swarm.scheduled_tick import LOCK

    try:
        stat = (runtime_dir() / f"{LOCK}.lock").stat()
        table = LOCKS_FILE.read_text()
    except OSError:
        return False
    holders = re.findall(r"^\d+:\s+FLOCK\s+\S+\s+\S+\s+\d+\s+([0-9a-f]+):([0-9a-f]+):(\d+)\s", table, re.MULTILINE)
    held = (os.major(stat.st_dev), os.minor(stat.st_dev), stat.st_ino)
    return any((int(major, 16), int(minor, 16), int(inode)) == held for major, minor, inode in holders)


def _proven():
    from scripts.events import state
    from scripts.scheduler import service
    from scripts.scheduler.core import Scheduler
    from scripts.swarm import scheduled_tick

    started = (service.holder(_scheduler_env()) or {}).get("started")
    try:
        return started is not None and scheduled_tick.delivered_at(Scheduler()) >= started
    except state.unavailable():
        return False


def schedule(caller: str) -> bool:
    """Register the swarm tick cron and make sure a scheduler serves it, naming ``caller`` in what it prints."""
    from scripts.events import state
    from scripts.scheduler.core import Scheduler
    from scripts.swarm import scheduled_tick

    try:
        scheduled_tick.ensure(Scheduler())
    except state.unavailable() as exc:
        print(
            f"the scheduled swarm tick could not be registered for {caller}: {type(exc).__name__}: {exc}",
            file=sys.stderr,
        )
        return False
    if supervise():
        print(f"started the scheduler for {caller}", file=sys.stderr)
    return True


def unschedule():
    from scripts.events import state
    from scripts.scheduler.core import Scheduler
    from scripts.swarm import scheduled_tick

    try:
        scheduled_tick.cancel(Scheduler())
    except state.unavailable() as exc:
        print(f"the scheduled swarm tick could not be cancelled: {type(exc).__name__}: {exc}", file=sys.stderr)


def undelivered() -> str:
    """Why the scheduler has not proven the swarm tick, empty when it has or when no swarm needs this workstation."""
    from scripts.scheduler.core import Scheduler
    from scripts.swarm import scheduled_tick

    if not hosts_work():
        return ""
    return scheduled_tick.undelivered(Scheduler(), _roots()[1], time.time())


def _kept():
    from scripts.events import state

    try:
        return undelivered()
    except state.unavailable() as exc:
        return f"the swarm tick delivery could not be read: {type(exc).__name__}: {exc}"


def worktree_run(unit_dir: Path, label: str = "swarm timer units") -> str:
    from scripts.targets._common import _install_module

    running = _install_module().AGENTIHOOKS_ROOT.resolve()
    if unit_dir.resolve() != UNIT_DIR.resolve() or not (running / ".git").is_file():
        return ""
    return f"this run comes from the git worktree {running}, so it leaves the shared {label} in {unit_dir} alone"


def _foreign_run(unit_dir: Path) -> str:
    from scripts.targets._common import _install_module

    if refusal := worktree_run(unit_dir):
        return refusal
    _i = _install_module()
    running, installed = _i.AGENTIHOOKS_ROOT.resolve(), _i.install_root().resolve()
    if running == installed or unit_dir.resolve() != UNIT_DIR.resolve():
        return ""
    return (
        f"this run comes from {running}, not the installed agentihooks at {installed}, "
        f"so it leaves the shared swarm timer units in {unit_dir} alone"
    )


def _scratch_binary(binary: str, unit_dir: Path) -> str:
    """Why ``binary`` or this interpreter is outside the installed CLI's environment; empty when both are inside."""
    if unit_dir.resolve() != UNIT_DIR.resolve():
        return ""
    from scripts.targets._common import _install_module

    link = _install_module()._cli_link()
    home = link.resolve().parent if link.exists() else None
    interpreter = Path(sys.executable)
    for path, where in ((Path(binary), Path(binary).resolve().parent), (interpreter, interpreter.parent.resolve())):
        if where != home:
            return (
                f"this run uses {path}, not the installed agentihooks at {link}, "
                f"so it leaves the shared swarm timer units in {unit_dir} alone"
            )
    return ""


def _shared_refusal(binary: str, unit_dir: Path) -> str:
    """Why this run may not touch the shared swarm units, empty when it runs the installed agentihooks."""
    return _foreign_run(unit_dir) or _scratch_binary(binary, unit_dir)


def ensure(
    binary: str, unit_dir: Path | None = None, run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run
) -> bool:
    unit_dir = unit_dir or UNIT_DIR
    refusal = _shared_refusal(binary, unit_dir)
    if refusal:
        print(refusal, file=sys.stderr)
        return False
    unit_dir.mkdir(parents=True, exist_ok=True)
    from scripts.hive import workstation

    if not workstation.runs_engine(os.environ):
        return _spoke_only(binary, unit_dir, run)
    if not hosts_work():
        return _anton_only(unit_dir, run)
    kept = _kept()
    expected = units(binary)
    if kept:
        print(f"the {UNIT} timer stays: {kept}", file=sys.stderr)
        changed, expected = False, {**expected, **tick_units()}
    else:
        changed = _retire(unit_dir, run)
    for name, text in expected.items():
        path = unit_dir / name
        if not _current(path, text):
            path.write_text(text)
            changed = True
    for name in DROPPED:
        if (unit_dir / name).exists():
            run(
                ["systemctl", "--user", "disable", "--now", name],
                capture_output=True,
                text=True,
                timeout=30,
                check=False,
            )
            (unit_dir / name).unlink()
            changed = True
    if changed:
        run(["systemctl", "--user", "daemon-reload"], capture_output=True, text=True, timeout=30, check=False)
    procs = [
        run(["systemctl", "--user", "enable", "--now", name], capture_output=True, text=True, timeout=30)
        for name in [*_services(expected), f"{WAITS}.timer", *([f"{UNIT}.timer"] if kept else [])]
    ]
    return schedule("the swarm timer install") and all(proc.returncode == 0 for proc in procs)


def guard(
    binary: str, unit_dir: Path | None = None, run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run
) -> bool:
    unit_dir = unit_dir or UNIT_DIR
    if refusal := _shared_refusal(binary, unit_dir):
        print(refusal, file=sys.stderr)
        return False
    recycle()
    supervise()
    if not _kept():
        if any((unit_dir / name).exists() for name in RETIRED) and _left(run) == "0" and _proven():
            return ensure(binary, unit_dir, run)
        return True
    enabled = ["systemctl", "--user", "is-enabled", "--quiet", f"{UNIT}.timer"]
    if all(_current(unit_dir / name, text) for name, text in tick_units().items()) and not (
        run(enabled, capture_output=True, text=True, timeout=30).returncode
    ):
        return True
    return ensure(binary, unit_dir, run)


def reconcile(
    binary: str, unit_dir: Path | None = None, run: Callable[..., subprocess.CompletedProcess[str]] = subprocess.run
) -> bool:
    unit_dir = unit_dir or UNIT_DIR
    if refusal := _shared_refusal(binary, unit_dir):
        print(refusal, file=sys.stderr)
        return False
    expected = units(binary)
    from scripts.hive import workstation

    current = all(_current(unit_dir / name, text) for name, text in expected.items())
    if (
        current
        and workstation.runs_engine(os.environ)
        and hosts_work()
        and not any((unit_dir / name).exists() for name in (*RETIRED, *DROPPED))
    ):
        names = [*_services(expected), f"{WAITS}.timer"]
        enabled = ["systemctl", "--user", "is-enabled", "--quiet"]
        if all(run([*enabled, name], capture_output=True, text=True, timeout=30).returncode == 0 for name in names):
            return schedule("the swarm timer reconcile")
    return ensure(binary, unit_dir, run)


def _roots():
    from scripts.targets._common import _install_module

    _i = _install_module()
    return _i.AGENTIHOOKS_ROOT, _i.install_root()


def installed_refusal():
    running, installed = (Path(root).resolve() for root in _roots())
    if running == installed:
        return ""
    return f"this run comes from {running}, not the installed agentihooks at {installed}"


def entry_point(scripts_dir=None, which=shutil.which):
    script = Path(scripts_dir or sysconfig.get_path("scripts")) / "agentihooks"
    found = which("agentihooks")
    if found and Path(found).resolve() == script.resolve():
        return found
    return str(script)
