"""agentihooks swarm-terminal setup|install|sync: the operator machine's terminal attach files, placed by reference,
and the scheduled jobs that refresh them and keep every hive's published workers in the operator's herdr."""

import argparse
import base64
import dataclasses
import hashlib
import json
import os
import subprocess
import sys
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any

import yaml

from scripts import openbao_kv, operator_env
from scripts.gates.base import Who
from scripts.hive.auth import HiveError
from scripts.scheduler import Scheduler
from scripts.scheduler.service import ensure_running
from scripts.scheduler.slots import CallableSlot
from scripts.swarm.ledger_client import LedgerClient
from scripts.swarm.store import RedisStore, SwarmError
from scripts.swarm_ledger import ledger_alerts
from scripts.swarm_v2.deployed import POLICY_ENV, pod_policy
from scripts.swarm_v2.herdr import hive_lifecycle, publications
from scripts.swarm_v2.herdr.attach import ClientHome, Run
from scripts.swarm_v2.herdr.capabilities import runner
from scripts.swarm_v2.herdr.hive_entries import Kept
from scripts.swarm_v2.herdr.operator_service import Service
from scripts.swarm_v2.herdr.upkeep import Upkeep
from scripts.swarm_v2.kubernetes import operator_terminal
from scripts.swarm_v2.kubernetes.operator_terminal import CA_KEY_ENV, authority

if TYPE_CHECKING:
    from scripts.inbox.record_client import StoreClient

CA_PATH = "agentihooks-swarm/terminal-attach"
CA_FIELD = "user_ca"
POLICY_MANIFEST = Path("k8s", "manifests", "swarm", "policy", "pod-policy.yaml")
POLICY_KEY = "pod-policy.json"
ANTONCORE_ENV = "AGENTIHOOKS_ANTONCORE_DIR"
# Not a top level *.env: the hooks autoload ~/.agentihooks/*.env into every agent session.
FOLDER = "swarm-terminal"
SETUP_ITEM = "operator-terminal-setup"
UNIT = "agentihooks-swarm-terminal.service"
TIMER = "agentihooks-swarm-terminal.timer"
SYNC = "agentihooks-swarm-terminal-sync.service"
LEGACY = (TIMER, UNIT, SYNC)
SYNC_SECONDS = 15
REFRESH_SECONDS = 900
OWNER = "swarm-terminal"
LIVE = ("active", "pending")
STATE_KEYS = {"due", "seen", "synced", "jump"}
HIVE_KEYS = ("hive_outages", "hive_machines", "hive_entries")
OPENBAO_NAMES = (openbao_kv.URL_ENV, openbao_kv.TOKEN_ENV)
OPENBAO_FILES = "~/.agentihooks/.env or a *.env companion beside it, such as ~/.agentihooks/openbao.env"


class SetupRefused(SwarmError):
    pass


@dataclass(frozen=True)
class Placement:
    root: Path

    @property
    def ca_key(self) -> Path:
        return self.root / CA_FIELD

    @property
    def policy(self) -> Path:
        return self.root / POLICY_KEY

    @property
    def env(self) -> Path:
        return self.root / "terminal.env"

    @property
    def alarm(self) -> Path:
        return self.root / "alarm"

    @property
    def schedule(self) -> Path:
        return self.root / "schedule.json"

    @property
    def state(self) -> Path:
        return self.root / "sync-state.json"


def _stage(path: Path, data: bytes) -> Path:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    staged = path.with_name(f".{path.name}.tmp")
    staged.unlink(missing_ok=True)
    with os.fdopen(os.open(staged, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as handle:
        handle.write(data)
    return staged


def _fingerprint(public: str) -> str:
    digest = hashlib.sha256(base64.b64decode(public.split()[1])).digest()
    return "SHA256:" + base64.b64encode(digest).decode().removesuffix("=")


def place_ca_key(placement: Placement, bao: openbao_kv.OpenBao) -> str:
    where = f"OpenBao {openbao_kv.MOUNT}/{CA_PATH}"
    try:
        values, _ = openbao_kv.read(bao, CA_PATH)
    except openbao_kv.OpenBaoError as error:
        raise SetupRefused(f"the terminal user CA could not be read from {where}: {error}") from None
    if not values.get(CA_FIELD):
        raise SetupRefused(f"the terminal user CA is missing from {where} field {CA_FIELD}")
    staged = _stage(placement.ca_key, values[CA_FIELD].encode())
    try:
        user_ca = authority({CA_KEY_ENV: str(staged)}).user_ca
        staged.replace(placement.ca_key)
    except SwarmError as refused:
        raise SetupRefused(str(refused)) from None
    finally:
        staged.unlink(missing_ok=True)
    return _fingerprint(user_ca)


def place_policy(placement: Placement, antoncore: Path) -> str:
    source = antoncore / POLICY_MANIFEST
    try:
        manifest = yaml.safe_load(source.read_text())
    except OSError as error:
        raise SetupRefused(f"the Pod policy manifest {source} is unreadable: {error.strerror}") from None
    except (yaml.YAMLError, UnicodeDecodeError):
        raise SetupRefused(f"the Pod policy in {source} is not a YAML ConfigMap") from None
    data = manifest.get("data") if isinstance(manifest, dict) else None
    text = data.get(POLICY_KEY) if isinstance(data, dict) else None
    if not isinstance(text, str):
        raise SetupRefused(f"the Pod policy in {source} carries no ConfigMap data {POLICY_KEY}")
    staged = _stage(placement.policy, text.encode())
    try:
        namespace = pod_policy(str(staged))["namespace"]
        staged.replace(placement.policy)
    except SwarmError as refused:
        raise SetupRefused(f"the Pod policy in {source} is refused: {refused}") from None
    finally:
        staged.unlink(missing_ok=True)
    return namespace


def settings(home: Path) -> dict[str, str]:
    lines = Placement(home / FOLDER).env.read_text().splitlines()
    return dict(line.split("=", 1) for line in lines)


def place(home: Path, bao: openbao_kv.OpenBao, antoncore: Path) -> dict:
    placement = Placement(home / FOLDER)
    fingerprint = place_ca_key(placement, bao)
    namespace = place_policy(placement, antoncore)
    env = f"{CA_KEY_ENV}={placement.ca_key}\n{POLICY_ENV}={placement.policy}\n"
    report = {
        "ca_key": str(placement.ca_key),
        "ca_fingerprint": fingerprint,
        "pod_policy": str(placement.policy),
        "namespace": namespace,
        "env_file": str(placement.env),
    }
    _stage(placement.env, env.encode()).replace(placement.env)
    clear_alarm(placement)
    return report


def clear_alarm(placement: Placement) -> None:
    try:
        raised = json.loads(placement.alarm.read_text()).get("raised", [])
    except (OSError, ValueError):
        raised = []
    ledger = LedgerClient() if raised else None
    for slug in raised:
        try:
            ledger.close_item_alerts(slug, SETUP_ITEM, "The operator terminal setup succeeded.")
        except SwarmError:
            continue
    placement.alarm.unlink(missing_ok=True)


def setup(root: Path, environ: Mapping[str, str], antoncore: str | None = None) -> int:
    try:
        bao = openbao_kv.from_env(environ)
        if bao is None:
            raise SetupRefused(
                f"it needs {openbao_kv.URL_ENV} and {openbao_kv.TOKEN_ENV}, set in the agentihooks env files: "
                + OPENBAO_FILES
            )
        report = place(root, bao, antoncore_dir(environ, antoncore))
    except SwarmError as refused:
        message = f"operator terminal setup refused: {refused}"
        print(message, file=sys.stderr, flush=True)
        alarm(root, environ, message)
        return 1
    reset_sync(Placement(root / FOLDER))
    print(json.dumps(report), flush=True)
    return 0


def _raised(placement: Placement, message: str) -> set[str]:
    try:
        entry = json.loads(placement.alarm.read_text())
    except (OSError, ValueError):
        return set()
    return set(entry["raised"]) if entry.get("message") == message else set()


def _swarms(environ: Mapping[str, str]) -> list[str]:
    from scripts.storage.errors import StoreError
    from scripts.swarm.store import redis_client

    try:
        return publications.connect(environ).slugs()
    except (OSError, StoreError, SwarmError):
        pass
    try:
        return RedisStore(redis_client()).slugs()
    except (OSError, StoreError, SwarmError):
        return []


def alarm(root: Path, environ: Mapping[str, str], message: str) -> None:
    placement = Placement(root / FOLDER)
    slugs = _swarms(environ)
    if not slugs:
        return
    raised = _raised(placement, message)
    ledger = LedgerClient()
    for slug in sorted(set(slugs) - raised):
        try:
            ledger.raise_alert(slug, ledger_alerts.SETUP, message, item=SETUP_ITEM)
        except SwarmError:
            continue
        raised.add(slug)
    entry = {"message": message, "raised": sorted(raised)}
    _stage(placement.alarm, json.dumps(entry).encode()).replace(placement.alarm)


def service(
    environ: Mapping[str, str],
    client: ClientHome,
    root: Path,
    run: Run | None = None,
    connect: Callable[[], RedisStore] | None = None,
) -> Service:
    try:
        placed = settings(root)
    except OSError:
        raise SetupRefused("the terminal files are not placed: run agentihooks swarm-terminal setup first") from None
    try:
        terminal = operator_terminal.terminal(
            {**environ, **placed}, client, run or runner(client.environment(dict(environ)))
        )
    except SwarmError as refused:
        raise SetupRefused(str(refused)) from None
    return Service(Upkeep(terminal), connect or (lambda: publications.connect(environ)))


def _saved(placement: Placement) -> dict[str, Any] | None:
    try:
        saved = json.loads(placement.state.read_text())
    except (OSError, ValueError):
        return None
    return saved if isinstance(saved, dict) and saved.keys() >= STATE_KEYS else None


def reset_sync(placement: Placement) -> None:
    saved = _saved(placement)
    if saved is None:
        placement.state.unlink(missing_ok=True)
        return
    fresh: dict[str, Any] = {"due": True, "seen": {}, "synced": None, "jump": None}
    fresh.update((key, saved[key]) for key in HIVE_KEYS if key in saved)
    _stage(placement.state, json.dumps(fresh).encode()).replace(placement.state)


def sync_pass(running: Service, root: Path, out=None) -> None:
    placement = Placement(root / FOLDER)
    saved = _saved(placement)
    if saved is not None:
        running.resume(saved)
    report = running.run_pass()
    _stage(placement.state, json.dumps(running.saved()).encode()).replace(placement.state)
    if report is not None:
        print(json.dumps(dataclasses.asdict(report)), file=out or sys.stdout, flush=True)


def sync_once(environ: Mapping[str, str], root: Path) -> int:
    sync_pass(service(environ, operator_terminal.client_home(environ), root), root)
    return 0


def drop_entry(label: str, environ: Mapping[str, str], root: Path) -> int:
    known = (_saved(Placement(root / FOLDER)) or {}).get("hive_machines", {})
    client = operator_terminal.client_home(environ)
    run, kept = runner(client.environment(dict(environ))), Kept(client.terminals)

    def bounded(command: list[str], **_: Any) -> subprocess.CompletedProcess[str]:
        return run(command)

    try:
        print(hive_lifecycle.drop_named(label, known, client.root, kept, bounded, int(time.time() * 1000)), flush=True)
    except HiveError as refused:
        raise SetupRefused(str(refused)) from None
    return 0


def _home(event: dict) -> Path:
    return Path(json.loads(event["payload"])["home"])


def _contained(command: str, work: Callable[[], object]) -> None:
    # A raised slot error stops this machine's scheduler runner for every job, so it is reported here instead.
    try:
        work()
    except SwarmError as refused:
        print(f"operator terminal {command} refused: {refused}", file=sys.stderr, flush=True)
    except Exception as error:
        print(f"operator terminal {command} failed: {type(error).__name__}: {error}", file=sys.stderr, flush=True)


def shell_environ() -> dict[str, str]:
    return {**os.environ, **operator_env.values(os.environ)}


def _setup_environ() -> dict[str, str]:
    inherited = {name: value for name, value in os.environ.items() if name not in OPENBAO_NAMES}
    return {**inherited, **operator_env.values(os.environ)}


def refresh(event: dict, _delivery_id: str, _redis: "StoreClient") -> None:
    root = _home(event)
    _contained("setup", lambda: setup(root, _setup_environ()))


def _awaiting_setup(placement: Placement) -> bool:
    return placement.alarm.exists() and not placement.env.exists()


def sync(event: dict, _delivery_id: str, _redis: "StoreClient") -> None:
    root = _home(event)
    if _awaiting_setup(Placement(root / FOLDER)):
        return
    _contained("sync", lambda: sync_once(shell_environ(), root))


def outside_agent(who: Who) -> None:
    if who.name or who.swarm:
        raise SetupRefused(
            f"the operator terminal setup runs only outside agent sessions, and {who.name or who.swarm} is one"
        )


def antoncore_dir(environ: Mapping[str, str], flag: str | None) -> Path:
    return Path(flag or environ.get(ANTONCORE_ENV) or Path.home() / "dev" / "tcc-ecosystem" / "antoncore")


def watch(event: dict, _delivery_id: str, _redis: "StoreClient") -> None:
    from scripts.scheduler import pane_hosts

    environ = {**shell_environ(), "AGENTIHOOKS_HOME": str(_home(event))}
    _contained("watch", lambda: pane_hosts.once(environ))


JOBS = (("refresh", refresh, REFRESH_SECONDS), ("sync", sync, SYNC_SECONDS), ("watch", watch, 120))


def _payload(root: Path) -> str:
    return json.dumps({"home": str(root)})


def _recorded(placement: Placement) -> dict:
    try:
        return json.loads(placement.schedule.read_text())
    except (OSError, ValueError):
        return {}


def _live(scheduler: Scheduler, entry_id: str) -> bool:
    try:
        return scheduler.get(entry_id).state in LIVE
    except KeyError:
        return False


def scheduled(root: Path, scheduler: Scheduler) -> bool:
    record = _recorded(Placement(root / FOLDER))
    return record.get("payload") == _payload(root) and all(_live(scheduler, record.get(name)) for name, _, _ in JOBS)


def _same_job(root: Path, slot: Callable[..., None]) -> Callable[[dict[str, Any]], bool]:
    """Picks the home's timers that call this slot, and those a lost store left with no target."""
    reference = CallableSlot.from_callback(slot).reference
    return lambda row: _home(row) == root and all(old.get("reference") == reference for old in row["slots"])


def schedule(root: Path, scheduler: Scheduler) -> None:
    if scheduled(root, scheduler):
        return
    placement, payload = Placement(root / FOLDER), _payload(root)
    record = {"payload": payload}
    for name, slot, seconds in JOBS:
        older = _same_job(root, slot)
        record[name] = scheduler.interval(owner=OWNER, payload=payload, every=seconds, slot=slot, replace=older).id
    _stage(placement.schedule, json.dumps(record).encode()).replace(placement.schedule)


def remove_units(unit_dir: Path, run: Callable = subprocess.run) -> None:
    present = [name for name in LEGACY if (unit_dir / name).exists()]
    if not present:
        return
    enabled = [name for name in (TIMER, SYNC) if name in present]
    try:
        if enabled:
            result = run(
                ["systemctl", "--user", "disable", "--now", *enabled], capture_output=True, text=True, timeout=30
            )
            if result.returncode:
                raise SetupRefused(f"systemctl could not disable {', '.join(enabled)}: {result.stderr.strip()}")
        for name in present:
            (unit_dir / name).unlink()
        run(["systemctl", "--user", "daemon-reload"], capture_output=True, text=True, timeout=30, check=True)
    except (OSError, subprocess.SubprocessError) as error:
        raise SetupRefused(f"systemctl could not remove {', '.join(present)}: {type(error).__name__}") from None


def _scheduler() -> Scheduler:
    from scripts.events import state

    try:
        scheduler = Scheduler()
        scheduler.document()
        return scheduler
    except state.unavailable() as error:
        raise SetupRefused(f"the scheduler store is unreachable: {type(error).__name__}") from None


def _unit_dir() -> Path:
    return Path.home() / ".config" / "systemd" / "user"


def installed(root: Path, unit_dir: Path | None = None, scheduler: Scheduler | None = None) -> bool:
    if any(((unit_dir or _unit_dir()) / name).exists() for name in LEGACY):
        return False
    return scheduled(root, scheduler or _scheduler())


def install(
    root: Path,
    unit_dir: Path | None = None,
    run: Callable = subprocess.run,
    scheduler: Scheduler | None = None,
    start: Callable | None = None,
) -> None:
    schedule(root, scheduler or _scheduler())
    remove_units(unit_dir or _unit_dir(), run)
    (start or ensure_running)()


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="agentihooks swarm-terminal", description="Operator terminal attach setup")
    sub = parser.add_subparsers(dest="command", required=True)
    setup = sub.add_parser("setup", help="Place the terminal user CA key and the Pod policy from their sources")
    setup.add_argument("--antoncore", help=f"antoncore checkout; defaults to {ANTONCORE_ENV}")
    installed = sub.add_parser(
        "install", help="Schedule setup and the herdr sync on the agentihooks scheduler, removing the old systemd units"
    )
    installed.add_argument(
        "--check", action="store_true", help="exit 0 only when both jobs are scheduled and no old systemd unit remains"
    )
    installed.add_argument("--if-configured", action="store_true", help="update only a previously installed schedule")
    sub.add_parser("sync", help="Run one sync of every hive's published workers into the operator's herdr")
    sub.add_parser("watch", help="Inspect owned swarm panes and recover missing viewers")
    sub.add_parser("pane-history", help="Print the last day of retained pane incident evidence")
    dropping = sub.add_parser(
        "drop-entry", help="Take one hive entry out of this machine's herdr list; the hive itself stays as it is"
    )
    dropping.add_argument("label", help="the name of the entry in herdr machine list")
    return parser


def main(
    argv: list[str], environ: Mapping[str, str] | None = None, who: Who | None = None, home: Path | None = None
) -> int:
    args = _parser().parse_args(argv)
    environ = os.environ if environ is None else environ
    root = home or Path(environ.get("AGENTIHOOKS_HOME") or Path.home() / ".agentihooks")
    try:
        if args.command not in {"install", "pane-history", "drop-entry"}:
            outside_agent(Who.from_env() if who is None else who)
    except SetupRefused as refused:
        print(f"operator terminal {args.command} refused: {refused}", file=sys.stderr)
        return 1
    if args.command == "setup":
        return setup(root, environ, args.antoncore)
    if args.command in {"watch", "pane-history"}:
        from scripts.scheduler import pane_hosts

        selected = {**environ, "AGENTIHOOKS_HOME": str(root)}
        return pane_hosts.once(selected) if args.command == "watch" else pane_hosts.evidence(selected)
    try:
        if args.command == "drop-entry":
            return drop_entry(args.label, environ, root)
        if args.command == "sync":
            return sync_once(environ, root)
        if args.check:
            return 0 if installed(root) else 1
        if args.if_configured and not Placement(root / FOLDER).schedule.is_file():
            return 0
        install(root)
        return 0
    except SwarmError as refused:
        print(f"operator terminal {args.command} refused: {refused}", file=sys.stderr)
        return 1
