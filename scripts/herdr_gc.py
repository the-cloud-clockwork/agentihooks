"""Close the herdr panes agentihooks launched once their agent is gone. A pane it never recorded is never read or
closed. Nothing closes inside the launch grace or the quiet window, when its swarm lists its agent unfinished, or
when its input line holds text."""

import hashlib
import os
import re
import stat
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from scripts import api_handover, herdr_host, herdr_panes
from scripts.herdr_host import HerdrError
from scripts.herdr_panes import PaneRecord
from scripts.inbox import wake
from scripts.swarm import idle, naming
from scripts.swarm.pane import typed_input

GRACE_ENV = "AGENTIHOOKS_HERDR_GC_GRACE_MINUTES"
DEFAULT_GRACE_MINUTES = 5
IDLE_MS = 5 * 60_000
RUN_FILE_AGE_S = 24 * 3600
RUN_SUFFIXES = (".sh", ".route", ".prompt", ".started", api_handover.SUFFIX)
SHELLS = frozenset({"bash", "zsh", "sh", "dash", "fish", "ksh", "tcsh", "csh"})
SHELL_TYPED = re.compile(r"[$#%>]\s+\S")
TITLED = rf"(?:{'|'.join(naming.TYPES.values())})-\d{{4,}}-[a-z][a-z0-9]*(?:-[a-z0-9]+)*"
MASTER_TITLED = rf"{naming.TYPES['master']}-\d+-[a-z0-9]+(?:-[a-z0-9]+)*"
SWEPT_TAB = re.compile(rf"{naming.PATTERNS['pane'].pattern}|{MASTER_TITLED}|{TITLED}")
STARTED_ROUTES = ("routed", "bare", "direct")
CLOSE, KEEP, FORGET = "close", "keep", "forget"
NO_SWARM, LIVE, RETIRED, STOPPED, REMOVED, UNKNOWN = "none", "live", "retired", "stopped", "removed", "unknown"
GONE = {RETIRED: "its agent was retired", STOPPED: "its swarm stopped", REMOVED: "its swarm was removed"}
READ_ERRORS = (HerdrError, OSError, subprocess.TimeoutExpired)


@dataclass(frozen=True)
class Finding:
    record: PaneRecord
    action: str
    reason: str
    task: str = ""
    idle_ms: int = 0


@dataclass(frozen=True)
class Emptied:
    kind: str
    ident: str


@dataclass(frozen=True)
class Context:
    environ: dict
    now_ms: int
    act: bool
    herdr: object
    owners: object


class Herdr:
    def __init__(self, environ: dict[str, str]):
        self.environ = environ

    def _call(self, *args: str) -> dict:
        return herdr_host._cli(list(args), self.environ)

    def list_panes(self) -> dict[str, dict]:
        return {pane["pane_id"]: pane for pane in self._call("pane", "list").get("panes", [])}

    def process_info(self, pane_id: str) -> dict:
        return self._call("pane", "process-info", "--pane", pane_id).get("process_info", {})

    def screen(self, pane_id: str) -> str:
        exe = herdr_host.binary()
        if exe is None:
            raise HerdrError("herdr is not installed")
        argv = [exe, "pane", "read", pane_id, "--source", "visible", "--format", "text"]
        done = subprocess.run(argv, capture_output=True, text=True, env=self.environ, timeout=30)
        if done.returncode:
            raise HerdrError(f"herdr pane read: {done.stderr.strip()}")
        return done.stdout

    def close_pane(self, pane_id: str) -> None:
        self._call("pane", "close", pane_id)

    def tabs(self) -> list[dict]:
        return self._call("tab", "list").get("tabs", [])

    def workspaces(self) -> list[dict]:
        return self._call("workspace", "list").get("workspaces", [])

    def close_tab(self, tab_id: str) -> None:
        self._call("tab", "close", tab_id)

    def close_workspace(self, workspace_id: str) -> None:
        self._call("workspace", "close", workspace_id)


def _connect(url: str):
    from scripts.swarm.store import RedisStore, redis_client

    return RedisStore(redis_client({"AGENTIHOOKS_SWARM_REDIS_URL": url} if url else None))


def _fate(store, record: PaneRecord) -> str:
    slug = record.owner_swarm
    if slug not in store.slugs():
        return UNKNOWN if record.swarm_store == herdr_panes.WITHHELD else REMOVED
    if store.config(slug).state == "stopped":
        return STOPPED
    names = {naming.plain(agent.name) for agent in store.agents(slug) if agent.state != "finished"}
    return LIVE if naming.plain(record.owner_session) in names else RETIRED


class Owners:
    """What became of a recorded pane's swarm agent, read from the swarm store it was launched against."""

    def __init__(self, connect=_connect, environ: dict[str, str] | None = None):
        self.connect, self.stores, self.environ = connect, {}, environ or {}

    def _store(self, record: PaneRecord):
        url = herdr_panes.store_url(record.swarm_store, self.environ) if record.owner_swarm else None
        if url is None:
            return None
        if url not in self.stores:
            try:
                self.stores[url] = self.connect(url)
            except Exception:
                self.stores[url] = None
        return self.stores[url]

    def state(self, record: PaneRecord) -> str:
        if not record.owner_swarm:
            return NO_SWARM
        store = self._store(record)
        try:
            return UNKNOWN if store is None else _fate(store, record)
        except Exception:
            return UNKNOWN

    def task(self, record: PaneRecord) -> str:
        store = self._store(record)
        try:
            agents = store.agents(record.owner_swarm) if store is not None else []
            found = [a.task for a in agents if naming.plain(a.name) == naming.plain(record.owner_session)]
        except Exception:
            return ""
        return found[-1] if found else ""

    def prompted_at(self, record: PaneRecord) -> int | None:
        store = self._store(record)
        try:
            if store is None:
                return None
            prefix = idle.key(record.owner_swarm, "prompt", "")
            names = {record.owner_session}
            names.update(
                key.removeprefix(prefix)
                for key in store.redis.scan_iter(match=f"{prefix}*")
                if naming.plain(key.removeprefix(prefix)) == naming.plain(record.owner_session)
            )
            times = (idle.last_prompt(store.redis, record.owner_swarm, name) for name in names)
            return max((at for at in times if at is not None), default=None)
        except Exception:
            return None


def grace_ms(environ: dict[str, str]) -> int:
    return int(float(environ.get(GRACE_ENV) or DEFAULT_GRACE_MINUTES) * 60_000)


def digest(screen: str) -> str:
    return hashlib.sha256(screen.encode()).hexdigest()


def _is_shell(process: dict) -> bool:
    argv = process.get("argv") or []
    return process.get("name") in SHELLS and all(arg.startswith("-") for arg in argv[1:])


def bare_shell(info: dict[str, Any]) -> bool:
    found = info.get("foreground_processes") or []
    return bool(found) and all(_is_shell(process) for process in found)


def _typed(screen: str, bare: bool) -> bool:
    if not bare:
        return bool(typed_input(screen))
    lines = [line for line in screen.splitlines() if line.strip()]
    return bool(lines) and bool(SHELL_TYPED.search(lines[-1]))


def _gone(record: PaneRecord, bare: bool, state: str) -> str:
    failed = bare and record.kind != "run-in-terminal" and record.route_status not in STARTED_ROUTES
    if failed:
        return "a failed launch left it at a bare shell"
    if state in GONE:
        return GONE[state]
    if not bare:
        return ""
    if record.kind == "run-in-terminal":
        return "its command exited and left a bare shell"
    return "its agent exited and left a bare shell"


def _forget(record: PaneRecord, ctx: Context, reason: str) -> Finding:
    if ctx.act:
        herdr_panes.forget(record, ctx.environ)
    return Finding(record, FORGET, reason)


def _look(record: PaneRecord, ctx: Context) -> Finding:
    state = ctx.owners.state(record)
    if state == UNKNOWN:
        return Finding(record, KEEP, "its swarm store cannot be read")
    if state == LIVE:
        return Finding(record, KEEP, "its agent is live")
    bare = bare_shell(ctx.herdr.process_info(record.pane_id))
    reason = _gone(record, bare, state)
    if not reason:
        return Finding(record, KEEP, "its agent is live")
    screen = ctx.herdr.screen(record.pane_id)
    if _typed(screen, bare):
        return Finding(record, KEEP, "its input line holds text")
    seen = digest(screen)
    active = record.active_at if seen == record.seen else ctx.now_ms
    if seen != record.seen:
        herdr_panes.update(record, ctx.environ, seen=seen, active_at=active)
    idle = ctx.now_ms - max(active, ctx.owners.prompted_at(record) or 0)
    if idle < max(wake.quiet_ms(ctx.environ), IDLE_MS):
        return Finding(record, KEEP, "used inside the quiet window")
    if ctx.act:
        ctx.herdr.close_pane(record.pane_id)
        herdr_panes.forget(record, ctx.environ)
    return Finding(record, CLOSE, reason, ctx.owners.task(record), idle)


def judge(record: PaneRecord, pane: dict | None, ctx: Context) -> Finding:
    if pane is None:
        return _forget(record, ctx, "herdr no longer lists it")
    if pane.get("terminal_id") != record.terminal_id:
        return _forget(record, ctx, "its pane id now holds another terminal")
    if ctx.now_ms - record.launched_at < grace_ms(ctx.environ):
        return Finding(record, KEEP, "inside the launch grace")
    try:
        return _look(record, ctx)
    except READ_ERRORS as exc:
        return Finding(record, KEEP, f"herdr could not read it: {exc}")


def _close_emptied(closed: list[PaneRecord], herdr) -> list[Emptied]:
    tabs, spaces = {r.tab_id for r in closed}, {r.workspace_id for r in closed}
    done = []
    try:
        for tab in herdr.tabs():
            if tab["tab_id"] in tabs and not tab.get("pane_count"):
                herdr.close_tab(tab["tab_id"])
                done.append(Emptied("tab", tab["tab_id"]))
        for space in herdr.workspaces():
            if space["workspace_id"] in spaces and not space.get("pane_count"):
                herdr.close_workspace(space["workspace_id"])
                done.append(Emptied("workspace", space["workspace_id"]))
    except READ_ERRORS:
        pass
    return done


def sweep(
    environ: dict[str, str], now_ms: int, act: bool, herdr: Herdr, owners: Owners, swarm_only: bool = False
) -> list:
    ctx = Context(environ, now_ms, act, herdr, owners)
    panes = herdr.list_panes()
    records = [record for record in herdr_panes.load(environ) if record.owner_swarm or not swarm_only]
    found = [judge(record, panes.get(record.pane_id), ctx) for record in records]
    closed = [f.record for f in found if f.action == CLOSE]
    return found + (_close_emptied(closed, herdr) if act and closed else [])


def close_dead_tabs(
    environ: dict[str, str], now_ms: int, herdr: Herdr, live: set[str], recorded: frozenset[str] = frozenset()
) -> list[str]:
    alive = {herdr_host.agent_name(name) for name in live}
    panes = herdr.list_panes()
    fresh = {
        record.tab_id
        for record in herdr_panes.load(environ)
        if now_ms - record.launched_at < grace_ms(environ)
        and panes.get(record.pane_id, {}).get("terminal_id") == record.terminal_id
    }
    closed = []
    for tab in herdr.tabs():
        label, tab_id = tab["label"], tab["tab_id"]
        if not SWEPT_TAB.fullmatch(label) or label in alive or tab_id in fresh:
            continue
        held = [pane_id for pane_id, pane in panes.items() if pane["tab_id"] == tab_id]
        if held and recorded.isdisjoint(held) and all(bare_shell(herdr.process_info(pane_id)) for pane_id in held):
            herdr.close_tab(tab_id)
            closed.append(tab_id)
    return closed


def lines(findings: list, act: bool) -> list[str]:
    out = []
    for found in findings:
        if isinstance(found, Emptied):
            out.append(f"closed {found.kind} {found.ident}, left empty")
        elif found.action == CLOSE:
            owner, task = found.record.owner_session or "no session", found.task or "none"
            idle = f"task {task}, idle {found.idle_ms // 60_000} minutes"
            verb = "closed" if act else "would close"
            out.append(f"{verb} pane {found.record.pane_id} of {owner}, {idle}: {found.reason}")
    return out


def _alive(pid: int, kill: Callable[[int, int], None] = os.kill) -> bool:
    try:
        kill(pid, 0)
    except (ProcessLookupError, OverflowError):
        return False
    except PermissionError:
        pass
    return True


def _launch_pid(path: Path) -> int | None:
    try:
        pid = int(path.with_suffix(".started").read_text())
    except (OSError, ValueError):
        return None
    return pid if pid > 0 else None


def _launch_file(path: Path, alive: Callable[[int], bool]) -> bool:
    if path.name.startswith("closing-"):
        pid = path.name.removeprefix("closing-")
        return pid.isdigit() and not alive(int(pid))
    if path.suffix not in RUN_SUFFIXES and not (path.name.startswith("profile-") and path.suffix == ".json"):
        return False
    launcher_pid = _launch_pid(path)
    return launcher_pid is None or not alive(launcher_pid)


def _older(path: Path, now_s: float) -> bool:
    try:
        found = path.stat()
    except OSError:
        return False
    return stat.S_ISREG(found.st_mode) and now_s - found.st_mtime > RUN_FILE_AGE_S


def stale_launch_files(folder: Path, now_s: float, alive: Callable[[int], bool] = _alive) -> list[Path]:
    if not folder.is_dir():
        return []
    return [path for path in sorted(folder.iterdir()) if _older(path, now_s) and _launch_file(path, alive)]


def clean_run_dir(folder: Path, now_s: float, act: bool, alive: Callable[[int], bool] = _alive) -> list[str]:
    out = []
    for path in stale_launch_files(folder, now_s, alive):
        if act:
            path.unlink(missing_ok=True)
        out.append(f"{'removed' if act else 'would remove'} {path.name}")
    return out


def run(environ: dict[str, str], now_ms: int, act: bool, swarm_only: bool = False) -> list[str]:
    out = clean_run_dir(herdr_panes.run_folder(environ), now_ms / 1000, act)
    if not herdr_host.binary() or not herdr_host.server_running(environ):
        return out
    try:
        found = sweep(environ, now_ms, act, Herdr(environ), Owners(environ=environ), swarm_only)
        return out + lines(found, act)
    except READ_ERRORS as exc:
        return [*out, f"herdr sweep failed: {exc}"]
