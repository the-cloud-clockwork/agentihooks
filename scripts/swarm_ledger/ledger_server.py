#!/usr/bin/env python3
"""Ledger server: serves the ledger pages and reads the ledger records; the ledger API service takes every write.

Usage:
  ledger_server.py --ensure   start it detached if it is not answering, print the base URL
  ledger_server.py --serve    run in the foreground
  ledger_server.py --stop     stop the detached server
  ledger_server.py --reload   hand the running server's socket to a fresh process on the current code

Env: LEDGER_DIR (default ~/development-ledger), LEDGER_HOST (127.0.0.1), LEDGER_PORT (8765),
SWARM_PUBLIC_URL and SWARM_ALLOWED_HOSTS (comma list) beside loopback, LEDGER_TLS_CERT and LEDGER_TLS_KEY to serve
https (clients trust LEDGER_CA_PEM), SWARM_RELOAD=1 for code reload
(--ensure sets it unless given), LEDGER_IMPECCABLE_LIVE=1 for the Impeccable live origin on a scratch server,
LEDGER_HEAP_TRACE=1 to 10 to trace allocations for the heap read with that many frames.
Idempotent: --ensure on a running server only prints the URL.
"""

import argparse
import email.message
import errno
import functools
import html
import http.cookies
import http.server
import importlib
import itertools
import json
import os
import re
import signal
import socket
import socketserver
import ssl
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import TYPE_CHECKING, Any, NoReturn, cast

if TYPE_CHECKING:
    from scripts.swarm_ledger.api.services import Services

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(1, str(Path(__file__).resolve().parents[2]))
from scripts.swarm_ledger import server_code  # noqa: E402

LOADED_CODE = server_code.LoadedCode()
if __name__ == "__main__":
    LOADED_CODE.install(sys._getframe().f_code)

import ledger_artifacts  # noqa: E402
import ledger_authority as authority  # noqa: E402
import ledger_bin  # noqa: E402
import ledger_core as core  # noqa: E402
import ledger_gate  # noqa: E402
import ledger_layout  # noqa: E402
import ledger_link  # noqa: E402
import ledger_media  # noqa: E402

from scripts.auth import switch  # noqa: E402
from scripts.swarm_ledger import (  # noqa: E402
    composition,
    heap_snapshot,
    ledger_closed,
    ledger_life,
    page_policy,
    ports,
    request_body,
    request_metrics,
    server_compose,
    server_handoff,
    server_lifetime,
    storage,
)
from scripts.swarm_ledger.events import Hub  # noqa: E402
from scripts.swarm_ledger.events.publishing import Publishing, publishing  # noqa: E402
from scripts.swarm_ledger.repository import hierarchy, postgres  # noqa: E402
from scripts.swarm_ledger.server_code import CODE_DIRS, code_digest, code_stamp  # noqa: E402

HOST, PORT = ledger_link.address()
BASE = f"{ledger_link.scheme()}://{HOST}:{PORT}"
PIDFILE = core.LEDGER_DIR / ".server.pid"
LOGFILE = core.LEDGER_DIR / ".server.log"
SERVER_WAIT = 5.0
COMPOSE_WAIT = 180.0
POLL_S = 0.05
DRAIN_S = 5.0
RELOAD_WAIT_S = 100.0
RELOAD_RETRY_FIRST_S = 30.0
RELOAD_RETRY_CAP_S = 900.0
WARM_PASSES = 5
CARRY = ".server.carry.json"
WATCHED = "LEDGER_WATCHED"
MODULES = "LEDGER_MODULES"
RELOAD = threading.Event()
HANDING = threading.Lock()
HANDED = threading.Event()
NEVER = threading.Event()
WATCH_PASS = threading.Lock()
HANDOFF = {}
THREADS_EXHAUSTED = 75
TLS_HANDSHAKE_S = 10
BODY_DRAIN_S = 2
FILE_ORIGIN = "null"
MAX_BODY = 1 << 20
ALLOWED_HOSTS = ledger_link.allowed_hosts()
ALLOWED_ORIGINS = ledger_link.allowed_origins()
CODE_DIR = Path(__file__).resolve().parent
ROOT = CODE_DIR.parents[1]
LOGO = ROOT / "media" / "agentihooks-logo.png"


HUB = Hub()
FOLLOW_S = 0.25
KEEP_S = 60.0
SWITCH_INTERVAL_S = 0.0005
SCHEDULER_UNAVAILABLE = threading.Event()
LOADED_STAMP = code_stamp()
LOADED_DIGEST = code_digest()


@functools.cache
def served_page():
    """The assets this process serves and their version, read once so a version URL never serves other bytes."""
    assets = {name: path.read_bytes() for name, path in core.static_assets().items()}
    return core.page_version(assets), assets


def served_version():
    return served_page()[0]


NO_DOCTOR = ("", False)


def page_view(state, fix_phase, watched):
    meta = {key: item for key, item in state["_meta"].items() if key not in ("seeds", "api_operations")}
    swarm = ports.swarm()
    marks = swarm.freeze.marks(state, hierarchy.project(state)[0], fix_phase, watched)
    status = swarm.phase_state.status({"tasks": [], **state})
    rows, closed = ledger_closed.trimmed(state)
    if closed:
        meta["closed"] = closed
    return {**state, **rows, "marks": marks, "phase_status": status, "_meta": {**meta, "limits": PAGE_LIMITS}}


def doctor_holds(slug: str) -> tuple[Any, bool]:
    from scripts.storage.errors import StoreError

    SwarmError = ports.swarm().store.SwarmError
    try:
        store = swarm_store()
        fix = ports.swarm().freeze.fix_phase(store.config(slug))
        peer = fix and store.peer(slug)
        records = stored.current(peer).state.get("freezes") or [] if peer and stored.exists(peer) else []
    except (SwarmError, StoreError, ValueError, OSError):
        return NO_DOCTOR
    return fix, any(r.get("verb") == "focus" and ports.swarm().freeze.ordered(r) for r in records)


def ledger_view(state, slug=None):
    view = page_view(state, *(doctor_holds(slug) if slug else NO_DOCTOR))
    view["_meta"].update(page_version=served_version(), crew=ledger_gate.crew(state["_meta"]))
    return view


def publish_ledger(slug, state):
    if HUB.has(slug):
        HUB.publish(slug, "ledger", ledger_view(state, slug))


def publish_snapshot(slug: str, state: dict) -> None:
    if HUB.has(slug):
        HUB.publish_snapshot(slug, "ledger", ledger_view(state, slug))


stored = storage.default()
repository = publishing(stored, publish_snapshot)


def all_summaries():
    return repository.list_summaries()


def ledger_summaries() -> list[dict[str, Any]]:
    marks = ledger_bin.marks()
    return [s for s in all_summaries() if marks.where(s["slug"]) == ledger_life.HOME]


def bin_summaries(now: int | None = None) -> list[dict[str, Any]]:
    now = core.now_ms() if now is None else now
    marks = ledger_bin.marks()
    found = [
        {
            **s,
            "active": s["slug"] in marks.active,
            "deleted_at": marks.trash[s["slug"]],
            "days_left": ledger_bin.days_left(marks.trash[s["slug"]], now),
        }
        for s in all_summaries()
        if s["slug"] in marks.trash
    ]
    return sorted(found, key=lambda s: s["deleted_at"], reverse=True)


def archive_summaries() -> list[dict[str, Any]]:
    marks = ledger_bin.marks()
    found = [
        {**s, **ledger_life.in_archive(s, marks)}
        for s in all_summaries()
        if marks.where(s["slug"]) == ledger_life.ARCHIVE
    ]
    return sorted(found, key=lambda s: s["archived_at"], reverse=True)


def life_of(slug: str) -> dict[str, Any]:
    row = next(s for s in all_summaries() if s["slug"] == slug)
    return ledger_life.of(row, ledger_bin.marks(), swarm_state(slug))


PAGE_POLICY = page_policy.policy(os.environ, core.LEDGER_DIR, PORT)
STATIC_RE = re.compile(r"/static/([0-9a-f]{12})/((?:[a-z]+/)?[a-z_]+\.(js|css))")
STATIC_TYPES = {"js": "text/javascript; charset=utf-8", "css": "text/css; charset=utf-8"}
ASSET_HEADERS = {"Cache-Control": "public, max-age=31536000, immutable", "X-Content-Type-Options": "nosniff"}
PAGE_HEADERS = {"Content-Security-Policy": PAGE_POLICY, "X-Content-Type-Options": "nosniff"}


def home_summaries() -> list[dict[str, Any]]:
    marks = ledger_bin.marks()
    rows = [{**s, "swarm": swarm_state(s["slug"])} for s in ledger_summaries()]
    return [{**row, **ledger_life.on_home(row, marks, row["swarm"])} for row in rows]


def index_page():
    """The HOME and BIN shell; its script builds the view and loads its rows from the v1 ledger and bin collections."""
    return core.HOME.read_bytes().decode().replace("__HOME_PAGE__", served_version())


def page_for(slug: str) -> str:
    """The ledger shell: the page's metadata and asset links, read without writing; the records load over the API."""
    title = repository.read(slug, "title").get("title") or slug
    values = {
        "PAGE": served_version(),
        "SLUG": html.escape(slug),
        "PORT": str(PORT),
        "TITLE": html.escape(title),
    }
    return re.sub(
        r"__LEDGER_(PAGE|SLUG|PORT|TITLE)__", lambda m: values[m.group(1)], core.SHELL.read_text(encoding="utf-8")
    )


SESSION_COOKIE = "ledger-session-"
SESSION_TARGET = re.compile(r"/api/(?:v1/ledgers/)?(?!v1/)([a-z0-9][a-z0-9-]*)")


def session_slug(path: str, headers: email.message.Message) -> str:
    """The ledger a request targets: its X-Ledger-Slug header, else the ledger named in its API path."""
    match = SESSION_TARGET.match(path)
    return headers.get("X-Ledger-Slug") or (match.group(1) if match else "")


def session_credential(headers: email.message.Message, path: str) -> None:
    """Carry the page session cookie of the targeted ledger as the credential of a same origin request naming none."""
    if headers.get("Authorization") or headers.get("X-Ledger-Token") or not headers.get("Cookie"):
        return
    if headers.get("Sec-Fetch-Site") not in (None, "same-origin"):
        return
    try:
        cookies = http.cookies.SimpleCookie(headers["Cookie"])
    except http.cookies.CookieError:
        return
    morsel = cookies.get(SESSION_COOKIE + session_slug(path, headers))
    if morsel is None or not morsel.value:
        return
    kind, _, value = morsel.value.partition(":")
    if kind == "bearer" and value:
        headers["Authorization"] = f"Bearer {value}"
    elif kind == "page" and value:
        headers["X-Ledger-Token"] = value


def auth_session(url: str, slug: str, headers: email.message.Message) -> tuple[int, str | None, int | None]:
    """Exchange the browser's operator assertion at the auth service: 200 with its signed token and lifetime, 403 when
    it refuses the operator, 503 when it cannot answer."""
    forwarded = {name: headers[name] for name in ("Cf-Access-Jwt-Assertion",) if headers.get(name)}
    request = urllib.request.Request(
        f"{url.rstrip('/')}/v1/ledgers/{slug}/token", data=b"", headers=forwarded, method="POST"
    )
    try:
        with urllib.request.urlopen(request, timeout=10) as reply:
            data = json.load(reply)["data"]
    except urllib.error.HTTPError as refused:
        return (403 if refused.code == 403 else 503), None, None
    except (OSError, ValueError, KeyError, TypeError):
        return 503, None, None
    return 200, f"bearer:{data['token']}", data["expires_in"]


def page_session(slug: str, headers: email.message.Message) -> tuple[int, str | None, int | None]:
    """The status, session credential and lifetime for a page session on the ledger.

    With an auth service and an operator assertion, or in edge mode, the credential is the auth service's signed
    operator token; outside an auth service, edge mode answers from the request's own Access assertion, with no
    credential issued since the edge authorizes every request on its own; otherwise it is the page credential, only
    while legacy credentials are on and outside edge mode, where the page credential is never read.
    """
    url = os.environ.get("AGENTIHOOKS_AUTH_URL")
    edge = os.environ.get("SWARM_AUTH_MODE") == "edge"
    if url and (edge or headers.get("Cf-Access-Jwt-Assertion")):
        return auth_session(url, slug, headers)
    if edge:
        return (
            (200, None, None)
            if authority.access_operator(headers.get("Cf-Access-Jwt-Assertion"))
            else (403, None, None)
        )
    if not switch.legacy(os.environ):
        return 503, None, None
    credential = cast("str | None", repository.token(slug))
    return (200, f"page:{credential}", None) if credential else (503, None, None)


@functools.cache
def swarm_store():
    connect = ports.swarm().store.connect

    return connect()


def swarm_status(slug, state=None):
    commands = ports.swarm().commands
    SwarmError = ports.swarm().store.SwarmError

    try:
        return commands.view(swarm_store(), slug)
    except SwarmError:
        return None
    except Exception as exc:
        sys.stderr.write(f"swarm status {slug}: {exc}\n")
        return None


STREAM_UNREAD = ("history", "transfers", "launch_checks")
STREAM_PARTS = (
    "config",
    "tasks",
    "agents",
    "quota",
    "doctor",
    "findings",
    "handoffs",
    "recovery",
    "context",
    "commands",
    "terminals",
    "executions",
    "lifecycle",
    "last_tick",
    "last_tick_activity",
    "top_bottleneck",
    "overlays_available",
    "gate_modes",
    "master_affinity",
    "done_today",
    "compact_limit",
    "admission",
    "swarm_lanes",
)


def stream_swarm(slug: str, ledger: Any, previous: dict[str, Any] | None = None) -> dict[str, Any] | None:
    """Swarm status for the page stream, without the records the page never reads; when the whole view fails, each
    page part is read on its own and a part that fails keeps its previous value."""
    status = swarm_status(slug, ledger)
    if status is None:
        status = stream_parts(slug, previous or {})
    return status and {key: item for key, item in status.items() if key not in STREAM_UNREAD}


def stream_parts(slug: str, previous: dict[str, Any]) -> dict[str, Any] | None:
    """The page swarm parts, retaining previous values without reading unused parts."""
    SwarmError = ports.swarm().store.SwarmError

    parts: dict[str, Any] = dict(previous)
    answered = False
    for name in STREAM_PARTS:
        try:
            parts.update(swarm_part(slug, name) or {})
            answered = True
        except SwarmError:
            return None
        except Exception as exc:
            sys.stderr.write(f"swarm part {slug} {name}: {exc}\n")
    return parts if answered and "config" in parts else None


def swarm_models():
    model_catalog = ports.swarm().model_catalog
    SwarmError = ports.swarm().store.SwarmError

    try:
        redis = swarm_store().redis
    except SwarmError:
        redis = None
    return model_catalog.catalog(dict(os.environ), redis, time.time())


def swarm_state(slug):
    SwarmError = ports.swarm().store.SwarmError

    try:
        return swarm_store().config(slug).state
    except SwarmError:
        return None
    except Exception as exc:  # HOME still renders; the log keeps why this read failed
        sys.stderr.write(f"swarm state {slug}: {exc}\n")
        return None


MAX_CAP = 50
MIN_COMPACT, MAX_COMPACT = 100, 1000
QUOTA_PROBE_TIMEOUT_S = 120
EFFORTS = ("low", "medium", "high", "xhigh")
CAPS = {
    "max_eng": ("max-eng-agents", 0, MAX_CAP),
    "max_ci": ("max-ci-agents", 0, MAX_CAP),
    "max_plan": ("max-plan-agents", 0, MAX_CAP),
    "masters_step": ("masters-step", 0, MAX_CAP),
    "compact_limit": ("compact-limit", MIN_COMPACT, MAX_COMPACT),
    "focus_weight": ("focus-weight", 0, 100),
}
PAGE_LIMITS = {
    "capacity": {key: [low, high] for key, (_, low, high) in CAPS.items()},
    "efforts": list(EFFORTS),
    "sync_cooldown_ms": core.SYNC_COOLDOWN_MS,
    "bin_days": ledger_artifacts.KEEP_DAYS,
}


def stream_resources(slug: str) -> dict:
    return {"swarm": stream_swarm(slug, None)}


SUMMARIES: dict[str, tuple[object, dict]] = {}
SECTIONS: dict[tuple[str, str], tuple[int, tuple[str, bool] | None, Any, dict[str, Any]]] = {}
SUMMARY_BUILDS: dict[str, threading.Lock] = {}


CREW_WINDOW_MS = 2 * 3600 * 1000


def active_crew(meta: dict[str, Any], now: int) -> list[dict[str, Any]]:
    """The crew rows of members seen within the page's active window, the only ones its stats and sync line use."""
    members: dict[str, Any] = meta.get("members") or {}
    seen = {name: member for name, member in members.items() if member.get("last_seen", 0) >= now - CREW_WINDOW_MS}
    return ledger_gate.crew({**meta, "members": seen})


def ledger_summary(slug: str) -> dict:
    from scripts.swarm_ledger.api import summary, task_list

    stored = task_list.rows(repository, slug)
    with SUMMARY_BUILDS.setdefault(slug, threading.Lock()):
        held = SUMMARIES.get(slug)
        if held is not None and held[0] is stored:
            return held[1]
        parts = repository.read(slug, *summary.READS)
        built = summary.build(parts, stored[2], PAGE_LIMITS)
        built["_meta"].update(page_version=served_version(), crew=active_crew(parts.get("_meta") or {}, core.now_ms()))
        SUMMARIES[slug] = (stored, built)
        return built


def stored_ledgers() -> Publishing:
    return cast("Publishing", repository)


def unchanged(older: dict[str, Any], newer: dict[str, Any]) -> bool:
    """Whether two reads gave the very same parts, as they do when no write touched any of them."""
    return older.keys() == newer.keys() and all(older[key] is value for key, value in newer.items())


def ledger_section(slug: str, name: str) -> Any:
    from scripts.swarm_ledger.api import summary, task_list
    from scripts.swarm_ledger.repository import refresh

    keys = summary.PART_READS[name]
    generation = stored_ledgers().generation(slug)
    holds: tuple[str, bool] | None = doctor_holds(slug) if name == "marks" else None
    cache_key = (slug, name)
    with SUMMARY_BUILDS.setdefault(f"{slug}/sections/{name}", threading.Lock()):
        held = SECTIONS.get(cache_key)
        if held is None or held[0] != generation or held[1] != holds:
            read = refresh.read_kept(repository, slug, *(key for key in keys if key != "tasks"))
            names = {key.partition(".")[0] for key in keys}
            parts: dict[str, Any] = {key: value for key, value in read.items() if key in names}
            if "tasks" in keys:
                parts["tasks"] = task_list.rows(repository, slug)[2]
            if held is not None and held[1] == holds and unchanged(held[3], parts):
                built = held[2]
            else:
                built = summary.part(name, parts, PAGE_LIMITS) if holds is None else summary.marks_part(parts, holds)
            held = (generation, holds, built, parts)
            SECTIONS[cache_key] = held
    result: Any = held[2]
    if name == "meta":
        meta: dict[str, Any] = held[3].get("_meta") or {}
        return {
            **result,
            "_meta": {
                **result["_meta"],
                "page_version": served_version(),
                "crew": active_crew(meta, core.now_ms()),
            },
        }
    return result


def swarm_part(slug: str, name: str) -> dict[str, Any]:
    return ports.swarm().commands.part(swarm_store(), slug, name)


def workspace_tails(slug, task_id):
    """The latest work folder lines the hive tick published for one task, read when its proof fold opens."""
    commands = ports.swarm().commands
    SwarmError = ports.swarm().store.SwarmError

    if not re.fullmatch(r"[A-Za-z0-9_-]+", task_id):
        raise ValueError(f"no work folder for task {task_id!r}")
    try:
        return commands.workspaces(swarm_store(), slug).get(task_id, {})
    except SwarmError:
        return {}


def refuse_write(*_: object) -> NoReturn:
    """The ledger server only reads; every ledger write goes to the ledger API service."""
    from scripts.swarm_ledger.api.errors import APIError

    raise APIError(405, "method_not_allowed", "The ledger server only reads; the ledger API service takes writes")


@dataclass(frozen=True)
class WriteHooks:
    """The write hooks the ledger API services call; each refuses unless given, as the read only ledger server leaves
    them, and the ledger API service gives them all."""

    bin_ledger: Callable[..., Any] = refuse_write
    write_layout: Callable[..., Any] = refuse_write
    write_gate: Callable[..., Any] = refuse_write
    relay_to_inbox: Callable[..., Any] = refuse_write
    deliver_alerts: Callable[..., Any] = refuse_write
    doctor: dict[str, list[str]] = field(default_factory=dict)
    control: Callable[..., Any] = refuse_write
    lifecycle: Callable[..., Any] = refuse_write
    refresh_quota: Callable[..., Any] = refuse_write
    control_argv: Callable[..., Any] = refuse_write
    doctor_phrase: Callable[..., Any] = refuse_write


def api_services(hooks: WriteHooks | None = None) -> "Services":
    """The ledger API services over the shared repository with the given write hooks; the ledger server passes none,
    so every write hook refuses, and the ledger API service passes them all."""
    from scripts.swarm_ledger import services
    from scripts.swarm_ledger.api.services import HttpPolicy, LedgerService, MediaService, Services, SwarmService

    writes = hooks or WriteHooks()
    ledger: LedgerService = services.Ledger(
        core=core,
        authority=authority,
        hub=HUB,
        layout_rows=ledger_layout.ROWS,
        layout_lists=ledger_layout.LISTS,
        home_summaries=home_summaries,
        bin_summaries=bin_summaries,
        archive_summaries=archive_summaries,
        life=life_of,
        bin_entries=ledger_bin.entries,
        bin_ledger=writes.bin_ledger,
        workspace_tails=workspace_tails,
        stream_resources=stream_resources,
        summary=ledger_summary,
        section=ledger_section,
        layout=ledger_layout.read,
        write_layout=writes.write_layout,
        write_gate=writes.write_gate,
        relay_to_inbox=writes.relay_to_inbox,
        deliver_alerts=writes.deliver_alerts,
    )
    swarm: SwarmService = services.Swarm(
        doctor=writes.doctor,
        store=swarm_store,
        status=swarm_status,
        part=swarm_part,
        models=swarm_models,
        control=writes.control,
        lifecycle=writes.lifecycle,
        refresh_quota=writes.refresh_quota,
        control_argv=writes.control_argv,
        doctor_phrase=writes.doctor_phrase,
    )
    media: MediaService = services.Media(
        media_store=ledger_media,
        artifact_store=ledger_artifacts,
        resolve_media=ledger_media.resolve,
        resolve_artifacts=ledger_artifacts.resolve,
    )
    return Services(
        repository=repository,
        ledger=ledger,
        swarm=swarm,
        media=media,
        policy=HttpPolicy(allowed_hosts=ALLOWED_HOSTS, allowed_origins=ALLOWED_ORIGINS, max_body=MAX_BODY),
    )


def sample_streams() -> None:
    """Publish swarm status for every ledger a stream is open on."""
    HUB.evict()
    for slug in HUB.watched():
        try:
            HUB.publish(slug, "swarm", stream_swarm(slug, HUB.resource(slug, "ledger"), HUB.resource(slug, "swarm")))
        except Exception as exc:  # the seed watcher that calls this must outlive any one ledger's readers
            sys.stderr.write(f"stream sample {slug}: {exc}\n")


def request_caller(headers) -> str:
    if headers is None:
        return "-"
    if headers.get("X-Ledger-Agent"):
        return headers["X-Ledger-Agent"]
    if headers.get("X-Ledger-Tick"):
        return "tick"
    return "controller" if headers.get("X-Controller-Credential") else "-"


class Handshake(Exception):
    pass


class ThreadingHTTPServer(http.server.ThreadingHTTPServer):
    daemon_threads = socketserver.ThreadingMixIn.daemon_threads

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        self.active = 0
        self.idle = threading.Condition()
        super().__init__(*args, **kwargs)

    def handle_error(self, *args):
        if not isinstance(sys.exc_info()[1], Handshake):
            super().handle_error(*args)

    def process_request(self, request: socket.socket, client_address: tuple[str, int]) -> None:
        with self.idle:
            self.active += 1
        try:
            super().process_request(request, client_address)
        except RuntimeError:
            os._exit(THREADS_EXHAUSTED)

    def process_request_thread(self, request: socket.socket, client_address: tuple[str, int]) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            with self.idle:
                self.active -= 1
                self.idle.notify_all()

    def drained(self, timeout: float) -> bool:
        with self.idle:
            return self.idle.wait_for(lambda: not self.active, timeout)


class Handler(BaseHTTPRequestHandler):
    tls: ssl.SSLContext | None = ledger_link.server_context()

    def setup(self):
        if self.tls is not None:
            self.request.settimeout(TLS_HANDSHAKE_S)
            try:
                self.request = self.tls.wrap_socket(self.request, server_side=True)
            except OSError as exc:
                raise Handshake from exc
            self.request.settimeout(None)
        super().setup()
        self.raw_rfile = self.rfile

    def log_message(self, fmt, *args):
        if self.path.startswith("/api/v1/"):
            caller = request_caller(getattr(self, "headers", None))
            sys.stderr.write(f"{time.strftime('%H:%M:%S')} {self.command} {self.path.partition('?')[0]} {caller}\n")
            return
        sys.stderr.write("%s %s\n" % (time.strftime("%H:%M:%S"), fmt % args))

    @request_metrics.measured
    def handle_one_request(self) -> None:
        self.command, self.path, self.raw_requestline = None, "/", b""
        self.rfile = getattr(self, "raw_rfile", self.rfile)
        return super().handle_one_request()

    def parse_request(self) -> bool:
        parsed = super().parse_request()
        request_metrics.arrived()
        if parsed:
            self.rfile = request_body.Body(self.rfile, request_body.length(self.headers))
            session_credential(self.headers, self.path)
        return parsed

    def send_response(self, code, message=None):
        unread = isinstance(getattr(self, "rfile", None), request_body.Body) and not self.rfile.drain(
            MAX_BODY, self.connection, BODY_DRAIN_S
        )
        super().send_response(code, message)
        if unread:
            self.send_header("Connection", "close")

    def finish(self):
        super().finish()
        if isinstance(getattr(self, "rfile", None), request_body.Body) and self.rfile.left != 0:
            request_body.linger(self.connection, BODY_DRAIN_S)

    def send(self, code, body, ctype):
        if self.path.startswith("/api/v1/") and code >= 400 and ctype != "application/json":
            body = json.dumps({"error": {"code": "forbidden" if code == 403 else "request_refused", "message": body}})
            ctype = "application/json"
        data = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        if self.path.startswith("/api/") and self.headers.get("Origin") == FILE_ORIGIN:
            self.send_header("Access-Control-Allow-Origin", FILE_ORIGIN)
        self.end_headers()
        with request_metrics.client():
            self.wfile.write(data)

    def send_header(self, keyword, value):
        super().send_header(keyword, value)
        if keyword.lower() == "content-type" and value.startswith("text/html"):
            for name, policy in PAGE_HEADERS.items():
                super().send_header(name, policy)

    def slug(self):
        return self.path.split("?", 1)[0].strip("/").removeprefix("api/").removesuffix(".html")

    def exists(self, slug):
        return core.SLUG_RE.match(slug) and repository.exists(slug)

    def refused(self, slug=None):
        if self.headers.get("Host") not in ALLOWED_HOSTS:
            return self.send(403, "host not allowed", "text/plain") or True
        if self.headers.get("Origin") not in (None, FILE_ORIGIN, *ALLOWED_ORIGINS):
            return self.send(403, "origin not allowed", "text/plain") or True
        if slug is not None:
            from scripts.swarm_ledger.api.errors import APIError

            try:
                self.principal = authority.caller(self.headers, repository.token(slug), slug)
            except APIError as exc:
                return self.send(exc.status, str(exc), "text/plain") or True
            if self.principal is None:
                return self.send(403, "missing or wrong ledger token", "text/plain") or True
        return False

    @request_metrics.measured
    def do_OPTIONS(self):
        self.send_response(204)
        if self.headers.get("Origin") == FILE_ORIGIN:
            self.send_header("Access-Control-Allow-Origin", FILE_ORIGIN)
            self.send_header("Access-Control-Allow-Methods", "GET")
            self.send_header(
                "Access-Control-Allow-Headers", "Content-Type, X-Ledger-Token, X-Ledger-Agent, X-Ledger-Slug"
            )
            if self.headers.get("Access-Control-Request-Private-Network") == "true":
                self.send_header("Access-Control-Allow-Private-Network", "true")
        self.end_headers()

    @request_metrics.measured
    @request_metrics.endpoint
    def do_GET(self):
        if self.path.startswith("/api/v1/"):
            from scripts.swarm_ledger import api

            return api.handle(self, api_services())
        route, slug = self.path.split("?", 1)[0], self.slug()
        if self.refused():
            return None
        if route == "/healthz":
            return self.send(200, json.dumps({"dir": str(core.LEDGER_DIR)}), "application/json")
        if route in ("/logo.png", "/favicon.ico"):
            return self.send_logo()
        if route.startswith("/media/"):
            return self.send_media(*route.removeprefix("/media/").partition("/")[::2])
        if route.startswith("/artifacts/"):
            return self.send_media(*route.removeprefix("/artifacts/").partition("/")[::2], store=ledger_artifacts)
        if route.startswith("/static/"):
            return self.send_static(route)
        if route == "/":
            return self.send(200, index_page(), "text/html; charset=utf-8")
        if route == "/api/layout":
            return self.send(200, json.dumps(ledger_layout.read()), "application/json")
        if route.startswith("/api/swarm/"):
            name, _, view = slug.removeprefix("swarm/").partition("/")
            return self.get_swarm(name, view)
        if not self.exists(slug):
            return self.send(404, "no such ledger", "text/plain")
        if route.startswith("/api/"):
            return self.send(410, f"read the ledger from /api/v1/ledgers/{slug}", "text/plain")
        return self.send(200, page_for(slug), "text/html; charset=utf-8")

    def get_swarm(self, slug, view):
        if view not in ("", "models") or not self.exists(slug):
            return self.send(404, "no such ledger", "text/plain")
        if self.refused(slug):
            return None
        if view:
            return self.send(200, json.dumps(swarm_models()), "application/json")
        status = swarm_status(slug)
        if status is None:
            return self.send(404, "no swarm for this ledger", "text/plain")
        return self.send(200, json.dumps(status), "application/json")

    def send_export(self, data):
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(data)

    def send_logo(self):
        try:
            data = LOGO.read_bytes()
        except OSError:
            return self.send(404, "no logo", "text/plain")
        self.send_response(200)
        self.send_header("Content-Type", "image/png")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "max-age=86400")
        self.end_headers()
        self.wfile.write(data)

    def send_static(self, route):
        match = STATIC_RE.fullmatch(route)
        version, assets = served_page()
        data = match and assets.get(match.group(2))
        if data is None or match.group(1) != version:
            return self.send(404, "no such asset", "text/plain")
        self.send_response(200)
        for keyword, value in {"Content-Type": STATIC_TYPES[match.group(3)], **ASSET_HEADERS}.items():
            self.send_header(keyword, value)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def send_media(self, slug, media_id, store=ledger_media):
        try:
            if not core.SLUG_RE.match(slug):
                raise ValueError("not a ledger")
            data = store.served(slug, media_id)
        except (ValueError, OSError):
            return self.send(404, "no such file", "text/plain")
        ctype = store.TYPES[media_id.rsplit(".", 1)[1]]
        self.send_response(200)
        self.send_header("Content-Type", f"{ctype}; charset=utf-8" if ctype.startswith("text/") else ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header(
            "Content-Security-Policy", "default-src 'none'; img-src data:; style-src 'unsafe-inline'; sandbox"
        )
        self.send_header("Cache-Control", "private, max-age=31536000, immutable")
        if self.headers.get("Origin") == FILE_ORIGIN:
            self.send_header("Access-Control-Allow-Origin", FILE_ORIGIN)
        self.end_headers()
        self.wfile.write(data)


def metrics_journal(action, *args):
    try:
        action(*args)
    except OSError as exc:
        sys.stderr.write(f"request metrics journal: {exc}\n")


@dataclass
class ReloadRetry:
    """When an unrequested code reload may try again after successors that failed to start."""

    clock: Callable[[], float] = time.monotonic
    failures: int = 0
    wait: float = 0.0
    until: float = 0.0

    def holds(self) -> bool:
        return self.clock() < self.until

    def failed(self) -> float:
        self.failures += 1
        self.wait = min(self.wait * 2, RELOAD_RETRY_CAP_S) if self.wait else RELOAD_RETRY_FIRST_S
        self.until = self.clock() + self.wait
        return self.wait


RELOAD_RETRY = ReloadRetry()


def reload_failed(reason: str) -> None:
    wait = RELOAD_RETRY.failed()
    plural = "" if RELOAD_RETRY.failures == 1 else "s"
    sys.stderr.write(f"reload: {reason}; this server keeps serving\n")
    sys.stderr.write(
        f"reload: {RELOAD_RETRY.failures} failed successor{plural}; the next unrequested reload waits {wait:.0f}s\n"
    )


def container_main(proc=Path("/proc")) -> bool:
    try:
        return (proc / str(os.getppid()) / "comm").read_text().startswith("containerd-shim")
    except OSError:
        return False


def reload_if_changed(
    started: int,
    server: ThreadingHTTPServer,
    code_dirs: tuple[Path, ...] = CODE_DIRS,
    hand_off: Callable[..., bytes | None] = server_handoff.hand_off,
    force: bool = False,
    loaded: str | None = None,
) -> int | None:
    """None once a successor took the socket and this server stopped accepting, else the code stamp to compare
    next; with loaded, code whose content still hashes to it reads as unchanged."""
    if code_dirs is CODE_DIRS and loaded is not None and not force:
        if not LOADED_CODE.changed():
            return started
        force = True
    stamp = code_stamp(code_dirs)
    if stamp == started and not force:
        return started
    if loaded is not None and not force and code_digest(code_dirs) == loaded:
        server_code.record(PIDFILE.parent, os.getpid(), stamp, code_dirs)
        return stamp
    argv = [sys.executable, str(CODE_DIR / "ledger_server.py"), "--serve"]
    if container_main():
        HANDOFF["exec"] = argv
        server.shutdown()
        return None
    try:
        held = hand_off(server.socket, argv, extra={WATCHED: ",".join(HUB.watched()), MODULES: loaded_modules()})
    except OSError as exc:
        reload_failed(f"the successor did not start: {exc}")
        return stamp
    if held is None:
        reload_failed("the successor never reported ready")
        return stamp
    try:
        HANDOFF["since"] = json.loads(held)
    except ValueError:
        HANDOFF["since"] = {}
    server.shutdown()
    return None


def write_carry(since: dict) -> None:
    path = core.LEDGER_DIR / CARRY
    staged = path.with_name(f"{CARRY}.{os.getpid()}")
    staged.write_text(json.dumps(stored.carry(since)))
    staged.replace(path)


def take_carry() -> list[str] | None:
    """The slugs whose committed copies the old server carried over."""
    path = core.LEDGER_DIR / CARRY
    try:
        text = path.read_text()
    except FileNotFoundError:
        return None
    path.unlink()
    try:
        carried = json.loads(text)
        stored.adopt_carried(carried)
    except Exception as exc:  # a broken carry leaves its ledgers to load from their rows
        sys.stderr.write(f"carry: {exc}\n")
        return None
    return list(carried)


def refresh_streams(slugs: list[str]) -> None:
    """Bring a warmed stream view up to a ledger the old server wrote after the successor built it."""
    for slug in slugs:
        if HUB.has(slug):
            try:
                publish_ledger(slug, repository.get_document(slug))
            except Exception as exc:
                sys.stderr.write(f"refresh stream {slug}: {exc}\n")


def request_reload(signum: int, frame: object) -> None:
    RELOAD.set()


def hand_over(started: int, server: ThreadingHTTPServer, force: bool = False) -> int | None:
    with HANDING:
        if HANDED.is_set():
            return None
        if not force and RELOAD_RETRY.holds():
            return started
        next_started = reload_if_changed(started, server, force=force, loaded=LOADED_DIGEST)
        if next_started is None:
            HANDED.set()
        return next_started


def answer_reloads(server: ThreadingHTTPServer, requested: threading.Event = RELOAD) -> None:
    while requested.wait():
        requested.clear()
        if hand_over(code_stamp(), server, force=True) is None:
            return


def reloading(environ=os.environ) -> bool:
    return environ.get("SWARM_RELOAD") == "1"


def scheduled_wait(interval: float, timeout: float | None = None) -> None:
    from scripts.scheduler.process_timer import wait
    from scripts.storage.errors import NotPermitted

    if not SCHEDULER_UNAVAILABLE.is_set():
        try:
            wait(interval, timeout=timeout)
            return
        except (OSError, NotPermitted) as exc:
            SCHEDULER_UNAVAILABLE.set()
            sys.stderr.write(f"scheduler wait unavailable, sleeping instead: {exc}\n")
    time.sleep(interval)


def watch_ledgers(
    server: ThreadingHTTPServer | None = None, interval: float = 2.0, stopping: threading.Event = NEVER
) -> None:
    started = LOADED_STAMP
    reloads = reloading()
    for passes in itertools.count():
        if reloads:
            next_started = hand_over(started, cast(ThreadingHTTPServer, server))
            if next_started is None:
                return
            started = next_started
        with WATCH_PASS:
            if stopping.is_set():
                return
            refresh_loaded_code()
            sample_streams()
            metrics_journal(request_metrics.persist)
        scheduled_wait(interval)


def listening(
    listener: socket.socket | None = None,
    handler: type[BaseHTTPRequestHandler] = Handler,
    address: tuple[str, int] | None = None,
) -> ThreadingHTTPServer:
    """An HTTP server for ``handler`` on ``address``, the ledger server's own read port by default, on ``listener`` when given."""
    server = ThreadingHTTPServer(address or (HOST, ledger_link.listen_port(PORT)), handler, bind_and_activate=False)
    server.request_queue_size = 128
    if listener is None:
        server.server_bind()
        server.server_activate()
    else:
        server.socket.close()
        server.socket = listener
    return server


def warm(passes: int = WARM_PASSES) -> None:
    """Load every open ledger, again while a pass still finds one written since, at most passes times."""
    held = {}
    for _ in range(passes):
        loaded = {}
        for summary in ledger_summaries():
            slug = summary["slug"]
            try:
                loaded[slug] = stored.current(slug)
            except Exception as exc:  # a ledger that fails to load stays cold and the handoff goes on
                sys.stderr.write(f"warm {slug}: {exc}\n")
        if all(held.get(slug) is entry for slug, entry in loaded.items()):
            return
        held.update(loaded)


def loaded_modules(modules=sys.modules) -> str:
    return ",".join(
        sorted(
            name
            for name, module in modules.items()
            if module is not None and name != "__main__" and name.rpartition(".")[2] != "ledger_server"
        )
    )


def warm_modules(environ=os.environ, load=importlib.import_module) -> None:
    for name in filter(None, environ.pop(MODULES, "").split(",")):
        try:
            load(name)
        except Exception:  # a module the new code no longer has stays unloaded
            continue


def refresh_loaded_code() -> None:
    count = len(LOADED_CODE.files)
    LOADED_CODE.capture()
    if len(LOADED_CODE.files) != count:
        server_code.record(PIDFILE.parent, os.getpid(), LOADED_STAMP, digest=LOADED_DIGEST, files=LOADED_CODE.files)


def warm_streams(environ=os.environ) -> list[str]:
    warmed = []
    for slug in filter(None, environ.pop(WATCHED, "").split(",")):
        try:
            HUB.open(slug, lambda slug=slug: stream_resources(slug))
        except Exception as exc:  # a view that fails to build loads on the page's own reconnect
            sys.stderr.write(f"warm stream {slug}: {exc}\n")
            continue
        HUB.close(slug)
        warmed.append(slug)
    return warmed


def follow_shared(interval: float = FOLLOW_S) -> None:
    """Publish each watched ledger's newer stored generation, whichever process wrote it to the store."""
    while True:
        for slug in () if core.LOCK.locked() else HUB.watched():
            try:
                repository.current(slug)
            except Exception as exc:  # one unreadable ledger must not stop the others following
                sys.stderr.write(f"shared follow {slug}: {exc}\n")
        scheduled_wait(interval, timeout=interval)


def keep_parts(interval: float = KEEP_S) -> None:
    """Read the whole copy and the page parts of the ledgers written last, so no visit waits for their first read; one
    it cannot read leaves the others read. The copy comes from the inner store, so it is not counted as published and
    a page that opens still gets it. The marks section is left out: it asks the message store, and the meta section
    reads the same parts."""
    from scripts.swarm_ledger.api import summary
    from scripts.swarm_ledger.repository import refresh

    while True:
        for row in ledger_summaries()[: refresh.LEDGERS_KEPT]:
            slug = row["slug"]
            try:
                stored.current(slug)
                for name in summary.PART_READS:
                    if name != "marks":
                        ledger_section(slug, name)
            except Exception as exc:
                sys.stderr.write(f"keep parts {slug}: {exc}\n")
        scheduled_wait(interval, timeout=interval)


def first_answers(slug: str) -> dict[str, Callable[[], object]]:
    """What a page asks first that imports code or builds its value on the first ask in a process, by name. The orders
    judge the inner store's copy, so it is not counted as published."""
    from scripts.swarm_ledger.api import hives, routes

    services = api_services()
    return {
        "hives": lambda: hives.view(swarm_store(), core.now_ms()),
        "marks": lambda: ledger_section(slug, "marks"),
        "orders": lambda: ports.swarm().order_check.read(
            stored.current(slug).state, routes.fix_phase(services, slug), slug
        ),
        "lifecycle": lambda: swarm_part(slug, "lifecycle"),
    }


def keep_answers(interval: float = KEEP_S) -> None:
    """Read each first answer of the ledgers written last once, and their swarm commands every time: the first read of
    those in a process fetches their whole history message by message, the later ones only what changed. Apart from
    keep_parts, which waits for no message store."""
    from scripts.swarm_ledger.repository import refresh

    answered: set[tuple[str, str]] = set()
    while True:
        for row in ledger_summaries()[: refresh.LEDGERS_KEPT]:
            slug = row["slug"]
            reads = {name: read for name, read in first_answers(slug).items() if (slug, name) not in answered}
            for name, read in (*reads.items(), ("commands", functools.partial(swarm_part, slug, "commands"))):
                try:
                    read()
                except Exception as exc:
                    sys.stderr.write(f"keep {name} {slug}: {exc}\n")
                else:
                    answered.add((slug, name))
        scheduled_wait(interval, timeout=interval)


def retrying(target, sleep=time.sleep, first=1.0, cap=30.0):
    @functools.wraps(target)
    def run(*args, **kwargs):
        delay = first
        while True:
            try:
                return target(*args, **kwargs)
            except Exception:  # an unresolved Redis name at pod start must not end the thread for good
                sys.stderr.write(f"{target.__name__} stopped, retrying in {delay:g}s: {sys.exc_info()[1]}\n")
                sleep(delay)
                delay = min(delay * 2, cap)

    return run


def finish_reload() -> None:
    argv = HANDOFF.pop("exec", None)
    if argv is not None:
        os.execv(sys.executable, argv)


def close_server(server: ThreadingHTTPServer, drained: bool) -> None:
    if not drained and not HANDOFF:
        os._exit(0)
    server.server_close()


def serve() -> None:
    from scripts.hub import projector
    from scripts.swarm_ledger.repository import host_entries

    sys.setswitchinterval(SWITCH_INTERVAL_S)
    predecessor = os.getppid()
    core.LEDGER_DIR.mkdir(parents=True, exist_ok=True)
    listener = server_handoff.inherited()
    warmed, carried = [], []
    if listener is not None:
        warm_modules()
        warm()
        warmed = warm_streams()
        server_handoff.announce(json.dumps(stored.generations()).encode())
        if storage.shared():
            server_handoff.wait_predecessor(predecessor)
    if listener is not None:
        carried = take_carry()
    metrics_journal(request_metrics.restore, core.LEDGER_DIR / request_metrics.JOURNAL_NAME)
    server = listening(listener)
    watching = threading.Event()
    threading.Thread(target=retrying(watch_ledgers), args=(server,), kwargs={"stopping": watching}, daemon=True).start()
    threading.Thread(target=answer_reloads, args=(server,), daemon=True).start()
    threading.Thread(target=refresh_streams, args=(warmed if carried is None else carried,), daemon=True).start()
    threading.Thread(target=retrying(follow_shared), daemon=True).start()
    threading.Thread(target=retrying(keep_parts), daemon=True).start()
    threading.Thread(target=retrying(keep_answers), daemon=True).start()
    stopped = server_lifetime.watch(server, core.LEDGER_DIR, PORT)
    LOADED_CODE.capture()
    server_code.record(PIDFILE.parent, os.getpid(), LOADED_STAMP, digest=LOADED_DIGEST, files=LOADED_CODE.files)
    print(f"ledger server on {BASE}, dir {core.LEDGER_DIR}", flush=True)
    drained = True
    try:
        with (
            host_entries.saved_every(host_entries.SERVER_CHANGES),
            host_entries.saved_behind(cast("Any", stored).copies),
            projector.running(repository, HUB),
        ):
            try:
                PIDFILE.write_text(str(os.getpid()))
                server.serve_forever(POLL_S)
            finally:
                stopped.set()
                HUB.drain()
                drained = server.drained(DRAIN_S)
    finally:
        close_server(server, drained)
        with WATCH_PASS:
            watching.set()
        metrics_journal(request_metrics.stop)
        if drained and "since" in HANDOFF:
            write_carry(HANDOFF.pop("since"))
        finish_reload()


def port_held() -> bool:
    with socket.socket() as probe:
        probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind((HOST, ledger_link.listen_port(PORT)))
        except OSError as exc:
            if exc.errno != errno.EADDRINUSE:
                raise
            return True
    return False


def server_process_alive() -> bool:
    try:
        pid = int(PIDFILE.read_text())
        os.kill(pid, 0)
    except (OSError, ValueError):
        return False
    if sys.platform != "linux":
        return True
    try:
        cmdline = Path(f"/proc/{pid}/cmdline").read_bytes()
    except OSError:
        return True
    return not cmdline or b"ledger_server.py" in cmdline


def wait_for(folder: Path) -> float:
    return COMPOSE_WAIT if server_compose.used(folder) else SERVER_WAIT


def start_server(compose: bool) -> bool:
    if compose:
        if error := server_compose.start(core.LEDGER_DIR):
            sys.exit(f"could not start the ledger service: {error}")
        return True
    if port_held() or server_process_alive():
        return False
    core.LEDGER_DIR.mkdir(parents=True, exist_ok=True)
    core.rotate_if_full(LOGFILE)
    with open(LOGFILE, "a") as log:
        subprocess.Popen(
            [sys.executable, os.path.abspath(__file__), "--serve"],
            stdout=log,
            stderr=log,
            stdin=subprocess.DEVNULL,
            start_new_session=True,
            env={
                **server_lifetime.environment(core.LEDGER_DIR, PORT),
                "SWARM_RELOAD": os.environ.get("SWARM_RELOAD", "1"),
            },
        )
    return True


def ensure():
    deadline = time.monotonic() + wait_for(core.LEDGER_DIR)
    compose = server_compose.used(core.LEDGER_DIR)
    started = False
    running = ledger_link.serving(url=BASE)
    while running is None:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            sys.exit(f"ledger server did not answer on {BASE}; see {LOGFILE} or docker compose logs ledger")
        if not started:
            started = start_server(compose)
        time.sleep(min(0.1, remaining))
        running = ledger_link.serving(timeout=min(1, remaining), url=BASE)
    if running != str(core.LEDGER_DIR):
        sys.exit(
            f"{BASE} already serves {running or 'no ledger folder'}, not {core.LEDGER_DIR}; stop that ledger server first"
        )
    print(BASE)


def stop():
    if server_compose.used(core.LEDGER_DIR) and (error := server_compose.stop(core.LEDGER_DIR)):
        sys.exit(f"could not stop the ledger service: {error}")
    if not PIDFILE.exists():
        return print(f"no server pidfile in {core.LEDGER_DIR}")
    pid = int(PIDFILE.read_text())
    try:
        cmdline = Path(f"/proc/{pid}/cmdline").read_bytes()
    except OSError:
        cmdline = b""
    if b"ledger_server.py" in cmdline:
        os.kill(pid, signal.SIGTERM)
    PIDFILE.unlink()
    print("stopped")


def recorded_pid() -> str:
    try:
        return PIDFILE.read_text()
    except OSError:
        return ""


def reload(wait: float = RELOAD_WAIT_S) -> str | None:
    if server_compose.used(core.LEDGER_DIR) and (error := server_compose.start(core.LEDGER_DIR)):
        sys.exit(f"could not start the ledger service: {error}")
    if not server_process_alive():
        return ensure()
    pid = recorded_pid()
    try:
        os.kill(int(pid), signal.SIGHUP)
    except (ValueError, ProcessLookupError):
        return ensure()
    deadline = time.monotonic() + wait
    while all((recorded_pid() == pid, server_process_alive())):
        if time.monotonic() >= deadline:
            sys.exit(f"the ledger server pid {pid} did not hand off within {wait:.0f} s; see {LOGFILE}")
        time.sleep(0.1)
    return ensure()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--ensure", action="store_true")
    group.add_argument("--serve", action="store_true")
    group.add_argument("--stop", action="store_true")
    group.add_argument("--reload", action="store_true")
    args = parser.parse_args()
    postgres.serve_as("ledger-server")
    composition.wire()
    if args.serve:
        signal.signal(signal.SIGHUP, request_reload)
        heap_snapshot.start()
        serve()
    elif args.ensure:
        ensure()
    elif args.reload:
        reload()
    else:
        stop()


if __name__ == "__main__":
    main()
