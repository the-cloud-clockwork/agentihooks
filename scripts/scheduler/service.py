import argparse
import asyncio
import fcntl
import hashlib
import json
import os
import signal
import socket
import subprocess
import sys
import time
from collections.abc import Generator, Mapping
from contextlib import contextmanager
from importlib import metadata
from pathlib import Path
from threading import Event
from typing import Any, TextIO, cast
from urllib.parse import urlsplit

from hooks.compat import real_home
from scripts import owned_launches
from scripts.scheduler.core import Scheduler

ROOT = Path(__file__).resolve().parents[2]
RECORD = "supervisor.json"
DRAIN_S = 30
UNREACHABLE_S = 300
UNREACHABLE = 3
REFUSED = 4
REFUSAL = "refused"
STOPS = {UNREACHABLE: "its state store did not answer", REFUSED: "its state store refused its credential"}
PASS_S = 1
PROBE_S = 30
WHOLE_S = 300
PACKAGES = ("site-packages", "dist-packages")
STARTER = "AGENTIHOOKS_SCHEDULER_STARTER"
UNIT = "agentihooks-scheduler.service"
UNIT_ENV = "AGENTIHOOKS_SCHEDULER_UNIT"
OWN_SETTINGS = frozenset(
    (
        "AGENTIHOOKS_SCHEDULER_STATE_BACKEND AGENTIHOOKS_SWARM_OLD_VOLUME AGENTIHOOKS_SWARM_KEY_PREFIX "
        "REDIS_KEY_PREFIX AGENTIHOOKS_HIVE_ID AGENTIHOOKS_HIVE_NAME AGENTIHOOKS_HIVE_URL "
        "AGENTIHOOKS_HIVE_LEDGER_CREDENTIAL AGENTIHOOKS_HIVE_WRITE_BOTH AGENTIHOOKS_HIVE_WRITE_LEAD SWARM_HIVE_ID "
        "AGENTIHOOKS_CONTROLLER_CREDENTIAL LEDGER_CA_FILE LEDGER_CA_PEM LEDGER_TLS_CERT LEDGER_TLS_KEY "
        "SWARM_ACCESS_CLIENT_ID SWARM_ACCESS_CLIENT_SECRET WORKTREE_ROOT"
    ).split()
)


class AlreadyRunning(RuntimeError):
    pass


class Refused(RuntimeError):
    """The state store refused the runner's credential, which no later pass can clear."""


class PackageGone(RuntimeError):
    """The installed package was taken away under a supervisor and no whole one came back in time."""


def runtime_dir(environ: Mapping[str, str] | None = None) -> Path:
    from scripts.events.state import backend
    from scripts.swarm.keyspace import ROOT
    from scripts.swarm.store import redis_url
    from scripts.swarm_ledger import ledger_link

    env = os.environ if environ is None else environ
    directory = Path.home() / ".cache" / "agentihooks" / "scheduler"
    if backend(env) == "bus":
        scoped = env.get("AGENTIHOOKS_BUS_SCOPED") == "1"
        identity = (
            env.get("AGENTIHOOKS_BUS") or "memory",
            env.get("AGENTIHOOKS_BUS_URL") or "",
            env.get("AGENTIHOOKS_DEPLOYMENT") or "",
            env.get("AGENTIHOOKS_HIVE_ID") or "",
            env.get("AGENTIHOOKS_SWARM") if scoped else None,
        )
        return directory / hashlib.sha256(json.dumps(identity).encode()).hexdigest()
    url = urlsplit(redis_url(env))
    endpoint = (url.scheme, url.hostname, url.port or 6379, url.path or "/0")
    member = "" if ledger_link.local_mode(env) else env.get("AGENTIHOOKS_HIVE_ID")
    if endpoint == ("redis", "127.0.0.1", 6379, "/0") and not member:
        return directory
    namespace = f"{ROOT}:hive:{member}" if member else ""
    identity = json.dumps((endpoint, namespace)).encode()
    return directory / hashlib.sha256(identity).hexdigest()


@contextmanager
def _locked(path: Path, name: str) -> Generator[TextIO]:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+") as handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise AlreadyRunning(f"scheduler {name} is already running") from exc
        try:
            handle.seek(0)
            handle.truncate()
            handle.write(str(os.getpid()))
            handle.flush()
            yield handle
        finally:
            fcntl.flock(handle, fcntl.LOCK_UN)


@contextmanager
def machine_lock(name: str, *, environ: Mapping[str, str] | None = None) -> Generator[TextIO]:
    directory = runtime_dir(environ) if environ is not None else runtime_dir()
    with _locked(directory / f"{name}.lock", name) as handle:
        yield handle


def _account_home() -> Path:
    """The home every process of this account shares; the own one where the account names none it can write."""
    try:
        home = real_home()
    except KeyError:
        return Path.home()
    return home if os.access(home, os.W_OK) else Path.home()


def _server(address: str) -> str:
    host = address.rpartition("//")[2].rpartition("@")[2].strip(" /").lower()
    return host if ":" in host else f"{host}:4222"


def _store_file(environ: Mapping[str, str]) -> Path | None:
    """The lock file of the timers a process with this environment serves, the same from every home folder of the
    account; None for a store no other process opens."""
    from scripts.events import config, scheduler_state
    from scripts.scheduler.core import bucket
    from scripts.storage.errors import NoSettings
    from scripts.swarm.keyspace import ENV, PRODUCTION
    from scripts.swarm_ledger import ledger_link

    try:
        opened = environ if environ.get(config.BACKEND_ENV) else config.store_environ(environ)
    except NoSettings:
        return None
    if opened.get(config.BACKEND_ENV) != "nats":
        return None
    bus = scheduler_state.backend(environ) == "bus"
    if ledger_link.local_mode(environ):
        home = environ.get("AGENTIHOOKS_HOME") or Path.home() / ".agentihooks"
        keys = [environ.get("REDIS_KEY_PREFIX") or "agenticore", str(home)]
    else:
        keys = [environ.get(ENV) or PRODUCTION]
    identity = (
        sorted(_server(address) for address in (opened.get(config.URL_ENV) or "").split(",")),
        socket.gethostname(),
        bucket(environ),
        bus,
        environ.get("AGENTIHOOKS_SWARM") if bus and environ.get(config.SCOPED_ENV) == "1" else None,
        keys,
    )
    name = hashlib.sha256(json.dumps(identity).encode()).hexdigest()
    return _account_home() / ".cache" / "agentihooks" / "scheduler" / "stores" / f"{name}.lock"


@contextmanager
def store_lock(environ: Mapping[str, str] | None = None) -> Generator[None]:
    """Held by the one supervisor that serves a store on this machine, whatever home folder it was started from."""
    path = _store_file(os.environ if environ is None else environ)
    if path is None:
        yield
        return
    with _locked(path, "supervisor of this store"):
        yield


def _store_pid(environ: Mapping[str, str]) -> int:
    """The process that serves the store on this machine, zero for none."""
    path = _store_file(environ)
    try:
        with store_lock(environ):
            return 0
    except AlreadyRunning:
        pass
    try:
        return int(path.read_text()) if path else 0
    except (OSError, ValueError):
        return 0


def _serve_seats(scheduler: Scheduler) -> None:
    """Move this host's seat crons into their swarm documents and back those up; a store that refuses or misses the
    pass leaves them on this host, where its own pass still fires them."""
    from scripts.events import state
    from scripts.scheduler.lease import Busy, LostLock
    from scripts.swarm import seat_crons

    skipped: tuple[type[BaseException], ...] = (*state.unavailable(), *state.refused(), Busy, LostLock)
    try:
        seat_crons.serve(scheduler)
    except skipped as exc:
        print(f"scheduler seat crons skipped: {type(exc).__name__}: {exc}", file=sys.stderr)


async def run(scheduler: Scheduler, stop: asyncio.Event | None = None) -> bool:
    """Dispatch due work every second until stopped; a pass that loses or cannot take the dispatch lock ends alone.

    Returns True when a proof swarm's runner stopped because its state store stayed silent for UNREACHABLE_S seconds,
    and raises Refused on the first pass the state store refuses the runner's credential.
    """
    from scripts.drills import scheduled_backup
    from scripts.events import state
    from scripts.scheduler.lease import Busy, LostLock
    from scripts.swarm.naming import PROOF_RE

    transient = state.unavailable()
    refused = state.refused()
    silence = state.unanswered()
    stopped = stop if stop is not None else _on_signals()
    silent_since: float | None = None
    scratch = PROOF_RE.fullmatch(str(os.environ.get("AGENTIHOOKS_SWARM"))) is not None
    with machine_lock("runner"):
        while not stopped.is_set():
            try:
                if os.environ.get("AGENTIHOOKS_BACKUP_SCHEDULE"):
                    await asyncio.to_thread(scheduled_backup.ensure, scheduler)
                await asyncio.to_thread(_serve_seats, scheduler)
                await asyncio.to_thread(scheduler.run_due)
                await asyncio.to_thread(scheduler.collect_runs)
                silent_since = None
            except (LostLock, Busy) as exc:
                silent_since = None
                print(f"scheduler pass ended: {exc}", file=sys.stderr)
            except refused as exc:
                reason = f"{type(exc).__name__}: {exc}"
                print(f"scheduler stops: the state store refused its credential ({reason})", file=sys.stderr)
                raise Refused(reason) from exc
            except silence:
                now = time.monotonic()
                silent_since = now if silent_since is None else silent_since
                if scratch and now - silent_since >= UNREACHABLE_S:
                    print(
                        f"scheduler stops: the state store did not answer for {UNREACHABLE_S} seconds", file=sys.stderr
                    )
                    return True
                print("scheduler pass skipped: the state store did not answer", file=sys.stderr)
            except transient:
                silent_since = None
                print("scheduler pass skipped: the state store did not answer", file=sys.stderr)
            try:
                await asyncio.wait_for(stopped.wait(), timeout=PASS_S)
            except TimeoutError:
                pass
    return False


def _on_signals() -> asyncio.Event:
    stopped = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(sig, stopped.set)
    return stopped


def _command(mode: str) -> list[str]:
    return [sys.executable, "-m", "scripts.scheduler.service", mode]


def supervise(stop: Event | None = None) -> int:
    stopped = stop if stop is not None else Event()
    loaded = build(ROOT)
    follow = _Follow()
    place = "package" if packaged(ROOT) else "checkout"
    starter = int(os.environ.get(STARTER) or 0)
    _mark_unit()
    _take_over(stopped)
    with machine_lock("supervisor"), store_lock():
        _identify(loaded)
        (runtime_dir() / REFUSAL).unlink(missing_ok=True)
        while not stopped.is_set():
            if (whole := _whole(loaded, stopped, starter)) is None:
                return 0
            loaded = whole
            child, launch = owned_launches.started(
                "scheduler-supervisor", lambda: subprocess.Popen(_command("run"), cwd=ROOT), owner_pid=os.getpid()
            )
            while child.poll() is None:
                if _ends(stopped, starter):
                    child.terminate()
                    child.wait()
                    launch.finish(child)
                    return 0
                if current := follow.moved(loaded):
                    print(
                        f"the scheduler supervisor {os.getpid()} restarts its runner {child.pid}: "
                        f"the {place} moved from {loaded} to {current}",
                        file=sys.stderr,
                    )
                    child.terminate()
                    child.wait()
                    loaded = current
                    _identify(loaded)
            launch.finish(child)
            print(f"the scheduler runner {child.pid} exited with code {child.returncode}", file=sys.stderr)
            if child.returncode == REFUSED:
                (runtime_dir() / REFUSAL).touch()
            if child.returncode in STOPS:
                print(f"the scheduler supervisor {os.getpid()} stops: {STOPS[child.returncode]}", file=sys.stderr)
                return child.returncode
            if _ends(stopped, starter):
                return 0
            print(f"the scheduler supervisor {os.getpid()} starts its runner again", file=sys.stderr)
    return 0


class _Follow:
    def __init__(self) -> None:
        self.asked = -float(PROBE_S)

    def moved(self, loaded: str) -> str:
        """A build other than the loaded one that a runner can start from now; a package is probed once in PROBE_S."""
        current = build(ROOT)
        if not current or current == loaded:
            return ""
        if packaged(ROOT):
            if time.monotonic() - self.asked < PROBE_S:
                return ""
            self.asked = time.monotonic()
            if not _answers(current):
                return ""
        return current


def _answers(current: str) -> bool:
    """True when the installed package answers one probe and still is that build, so what it needs is in place too."""
    try:
        probed = subprocess.run(
            _command("probe"), cwd=ROOT, stdin=subprocess.DEVNULL, capture_output=True, timeout=PROBE_S
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return probed.returncode in (0, REFUSED) and build(ROOT) == current


def _whole(loaded: str, stopped: Event, starter: int) -> str | None:
    """The build the next runner starts from, waited for while an installed package is being replaced and named in the
    record when it is a new one; None when the supervisor ends first."""
    if not packaged(ROOT):
        return loaded
    deadline = time.monotonic() + WHOLE_S
    while not (current := build(ROOT)) or (current != loaded and not _answers(current)):
        if _ends(stopped, starter):
            return None
        if time.monotonic() >= deadline:
            raise PackageGone(f"the installed package at {ROOT} did not come back within {WHOLE_S} seconds")
    if current != loaded:
        _identify(current)
    return current


def _ends(stopped: Event, starter: int) -> bool:
    """Wait one second for a stop, then end when the starter is gone; a signal prints its own line from the handler."""
    if stopped.wait(1):
        return True
    if not _abandoned(starter):
        return False
    print(f"the scheduler supervisor {os.getpid()} stops: its starter {starter} is gone", file=sys.stderr)
    return True


def _mark_unit() -> None:
    if not os.environ.get(UNIT_ENV):
        return
    import hooks.config  # noqa: F401  the folder must match callers that load ~/.agentihooks/*.env

    directory = runtime_dir()
    directory.mkdir(parents=True, exist_ok=True)
    (directory / UNIT).write_text(UNIT)


def _take_over(stopped: Event) -> None:
    """A supervisor started by its unit drains one started outside it, from any home folder, so systemd keeps owning the
    scheduler, and one of an installed package waits for the end of one that names no build."""
    if os.environ.get(UNIT_ENV):
        _unit_takes_over()
        return
    if not packaged(ROOT):
        return
    held = holder(os.environ) or {}
    pid = int(held.get("pid") or 0)
    if not pid or pid == os.getpid():
        return
    if _nameless(held):
        with machine_lock("successor"):
            print(
                f"the scheduler supervisor {os.getpid()} takes over from supervisor {pid}, which names no build",
                file=sys.stderr,
            )
            while not drain(pid, os.environ) and not stopped.is_set():
                if (holder(os.environ) or {}).get("pid") != pid:
                    return
                print(f"the scheduler supervisor {pid} still finishes its pass", file=sys.stderr)


def _unit_takes_over() -> None:
    seen = {0, os.getpid()}
    for read in (lambda: int((holder(os.environ) or {}).get("pid") or 0), lambda: _store_pid(os.environ)):
        if (pid := read()) in seen:
            continue
        seen.add(pid)
        print(f"the scheduler unit takes over from supervisor {pid}, started outside it", file=sys.stderr)
        if not drain(pid, os.environ):
            print(f"the scheduler supervisor {pid} still held its lock after {DRAIN_S} seconds", file=sys.stderr)


def _nameless(held: Mapping[str, object]) -> bool:
    """True for a supervisor of this installed package whose record names no build, so it can never notice a new one."""
    return held.get("root") == str(ROOT) and not held.get("revision") and bool(build(ROOT))


def _unit_owns(directory: Path) -> bool:
    return (directory / UNIT).is_file() and (Path.home() / ".config" / "systemd" / "user" / UNIT).is_file()


def _start_unit() -> bool:
    start = ["systemctl", "--user", "start", "--no-block", UNIT]
    try:
        started = subprocess.run(start, stdin=subprocess.DEVNULL, capture_output=True, timeout=30, check=False)
    except (OSError, subprocess.SubprocessError):
        return False
    return started.returncode == 0


def _abandoned(starter: int) -> bool:
    return bool(starter) and os.getppid() != starter


def _identify(loaded: str) -> None:
    record = {"pid": os.getpid(), "root": str(ROOT), "revision": loaded, "started": time.time()}
    (runtime_dir() / RECORD).write_text(json.dumps(record))


def packaged(root: Path | str) -> bool:
    return Path(root).name in PACKAGES


def build(root: Path | str) -> str:
    """The commit of a checkout, or the commit or version of an installed package, empty while it is being replaced."""
    return _package_build(Path(root)) if packaged(root) else revision(root)


def _package_build(root: Path) -> str:
    """What the installer recorded; it writes INSTALLER after every other file, so a package without it is not whole."""
    found = list(root.glob("agentihooks-*.dist-info"))
    if len(found) != 1 or not (found[0] / "INSTALLER").is_file():
        return ""
    origin: dict[str, dict[str, str]] = {}
    try:
        origin = json.loads((found[0] / "direct_url.json").read_text())
    except FileNotFoundError:
        pass
    except (OSError, ValueError):
        return ""
    return origin.get("vcs_info", {}).get("commit_id") or found[0].name.removeprefix("agentihooks-").removesuffix(
        ".dist-info"
    )


def revision(root: Path | str) -> str:
    try:
        shown = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "HEAD"], capture_output=True, text=True, timeout=10
        )
    except (OSError, subprocess.SubprocessError):
        return ""
    return shown.stdout.strip() if shown.returncode == 0 else ""


def holder(environ: Mapping[str, str]) -> dict[str, Any] | None:
    try:
        with machine_lock("supervisor", environ=environ):
            return None
    except AlreadyRunning:
        pass
    directory = runtime_dir(environ)
    try:
        pid = int((directory / "supervisor.lock").read_text())
    except (OSError, ValueError):
        pid = 0
    try:
        record = json.loads((directory / RECORD).read_text())
    except (OSError, ValueError):
        return {"pid": pid}
    if isinstance(record, dict) and (known := cast(dict[str, Any], record)).get("pid") == pid:
        return known
    return {"pid": pid}


def drain(pid: int, environ: Mapping[str, str]) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    deadline = time.monotonic() + DRAIN_S
    while holder(environ) is not None or _store_pid(environ) == pid:
        if time.monotonic() >= deadline:
            return False
        time.sleep(1)
    return True


def installed() -> bool:
    """Whether this code is the installed agentihooks, never a linked git worktree or a copy beside a package."""
    from scripts.install import install_root

    if (ROOT / ".git").is_file():
        return False
    return (_package_folder() or install_root()).resolve() == ROOT.resolve()


def _package_folder() -> Path | None:
    """The folder a package keeps its code in, None where its metadata only points at a checkout."""
    try:
        folder = Path(str(metadata.distribution("agentihooks").locate_file("")))
    except metadata.PackageNotFoundError:
        return None
    return folder if packaged(folder) and (folder / "scripts" / "scheduler" / "service.py").is_file() else None


def service_environ(environ: Mapping[str, str]) -> dict[str, str]:
    """What the service and its jobs start with: the terminal server's list and the settings only they need, so nothing
    of the agent whose launch starts it. The swarm passes only where it names the store, for a proof or a scoped bus."""
    from scripts import herdr_host, proof_own_ledger, runtime_env
    from scripts.drills import scheduled_backup

    listed = OWN_SETTINGS | runtime_env.STORE_NAMES | proof_own_ledger.NAMES | scheduled_backup.ENV
    if environ.get("AGENTIHOOKS_BUS_SCOPED") == "1" or runtime_env.proof_names(environ):
        listed |= {"AGENTIHOOKS_SWARM"}
    return herdr_host.kept_environ(environ, listed)


def _spawn_env(active: Mapping[str, str]) -> dict[str, str]:
    return dict(active) if installed() else {**active, STARTER: str(os.getpid())}


def _refusal_cleared(refusal: Path, active: Mapping[str, str]) -> bool:
    """True when no refusal stands or a probe read with this environment is accepted, which removes the refusal."""
    if not refusal.is_file():
        return True
    try:
        probed = subprocess.run(
            _command("probe"), cwd=ROOT, env=active, stdin=subprocess.DEVNULL, capture_output=True, timeout=30
        )
    except (OSError, subprocess.SubprocessError):
        return False
    if probed.returncode:
        return False
    refusal.unlink()
    return True


def probe(scheduler: Scheduler) -> int:
    """Read the scheduler entries once through the runner's own store: REFUSED when it refuses the credential."""
    from scripts.events import state

    try:
        scheduler.state.get(scheduler.name("entries"))
    except state.refused():
        return REFUSED
    return 0


def ensure_running(environ: Mapping[str, str] | None = None) -> bool:
    from scripts.events import config
    from scripts.events.state import backend

    active = service_environ(os.environ if environ is None else environ)
    if backend(active) != "bus" and not (
        active.get(config.STORE_ENV) == "records"
        or (config.on_records(active) and config.store_environ(active).get(config.BACKEND_ENV) == "nats")
    ):
        return False
    try:
        with machine_lock("startup", environ=active):
            replaced = packaged(ROOT) and _nameless(holder(active) or {})
            with machine_lock("successor" if replaced else "supervisor", environ=active):
                pass
            if not _refusal_cleared(runtime_dir(active) / REFUSAL, active):
                return False
            if _unit_owns(runtime_dir(active)) and _start_unit():
                return True
            with store_lock(active):
                pass
            with (runtime_dir(active) / "scheduler.log").open("ab") as log:
                owned_launches.recorded(
                    "scheduler-supervisor",
                    lambda: subprocess.Popen(
                        _command("supervise"),
                        cwd=Path(__file__).resolve().parents[2],
                        env=_spawn_env(active),
                        stdin=subprocess.DEVNULL,
                        stdout=log,
                        stderr=log,
                        start_new_session=True,
                    ),
                    runtime_dir(active),
                )
        return True
    except AlreadyRunning:
        return False


def _supervised() -> int:
    stop = Event()
    previous = {sig: signal.getsignal(sig) for sig in (signal.SIGTERM, signal.SIGINT)}

    def stopping(number: int, frame: object) -> None:
        unit = " from its unit" if os.environ.get(UNIT_ENV) else ""
        print(f"the scheduler supervisor {os.getpid()} stops on {signal.Signals(number).name}{unit}", file=sys.stderr)
        stop.set()

    try:
        for sig in previous:
            signal.signal(sig, stopping)
        return supervise(stop)
    except AlreadyRunning:
        raise
    except BaseException as exc:
        print(f"the scheduler supervisor {os.getpid()} exits on {type(exc).__name__}: {exc}", file=sys.stderr)
        raise
    finally:
        for sig, handler in previous.items():
            signal.signal(sig, handler)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="agentihooks scheduler service")
    parser.add_argument("mode", choices=("run", "supervise", "probe"))
    args = parser.parse_args(argv)
    try:
        if args.mode == "probe":
            return probe(Scheduler())
        if args.mode == "run":
            if asyncio.run(run(Scheduler())):
                return UNREACHABLE
        else:
            return _supervised()
    except AlreadyRunning as exc:
        print(str(exc), file=sys.stderr)
        return 2
    except Refused:
        return REFUSED
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
