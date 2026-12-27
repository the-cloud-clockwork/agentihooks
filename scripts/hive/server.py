"""The hive endpoint: POST /hive/refresh {"ledger_credential": ...} answers with who the member is and its bus login."""

import ipaddress
import json
import os
import socket
import ssl
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import TYPE_CHECKING, Any, cast

from scripts.events import state
from scripts.hive import auth, both_stores, own_bus

if TYPE_CHECKING:
    from collections.abc import Callable

    from scripts.hive.nats_grant import Signer
    from scripts.inbox.record_client import StoreClient

MAX_BODY = 4096
REQUEST_TIMEOUT_S = 10
MAX_HANDLERS = 32
REQUEST_DEADLINE_S = 30
STORE_STALLED = "the hive store did not answer; try again"
STORE_SHUT = "the hive endpoint is refused by its own store; trying again changes nothing"
REFRESH_PATH = "/hive/refresh"
BAD_REFRESH_BODY = "the body must be a JSON object with a string ledger_credential"


class Dropped(Exception):
    pass


class _TLSHandler(BaseHTTPRequestHandler):
    tls: ssl.SSLContext | None = None

    def setup(self):
        if self.tls is not None:
            self.request.settimeout(self.timeout)
            try:
                self.request = self.tls.wrap_socket(self.request, server_side=True)
            except OSError as exc:
                raise Dropped from exc
        super().setup()

    def finish(self):
        super().finish()
        if isinstance(self.request, ssl.SSLSocket):
            try:
                self.request.unwrap()
            except OSError:
                pass


def _grant(redis: "StoreClient", credential: str, signer: "Signer | None") -> dict[str, Any]:
    """The member's grant, carrying what the deployment sets: the stores read from NATS, those written to both, and
    which store leads. A host on an older release reads redis_url and fails when the field is missing, so it is sent empty."""
    granted = _granted(redis, credential, signer)
    lists = {
        "state_bus_buckets": state.BUS_BUCKETS_ENV,
        "hive_write_both": both_stores.BOTH_ENV,
        "hive_write_lead": both_stores.LEAD_ENV,
    }
    settings = {field: os.environ[name] for field, name in lists.items() if name in os.environ}
    return {**granted, "redis_url": "", **settings}


def _granted(redis: "StoreClient", credential: str, signer: "Signer | None") -> dict[str, Any]:
    if signer is None:
        return {**auth.refresh(redis, credential), **own_bus.answer(os.environ)}
    from scripts.hive import bus_revocations, nats_grant

    if member := auth.member_of(redis, credential):
        nats_grant.require_listed(signer, member)
    bus_revocations.issued(redis)
    grant = auth.refresh(redis, credential)
    swarms = nats_grant.require_listed(signer, grant["id"])
    master = grant["id"] in auth.masters(redis)
    state_admin = grant["id"] in auth.state_admins(os.environ)
    credentials = nats_grant.mint(signer, grant["id"], master, state_admin)
    signed = {**grant, "nats_credentials": credentials, "bus_url": signer.url}
    return {**signed, "bus_scoped": True, "bus_swarms": list(swarms)}


def _reply(exc: auth.HiveError) -> str:
    """The refusal text a caller sees; a store refusal's own text goes to the server log only."""
    if not isinstance(exc, auth.StoreRefused):
        return str(exc)
    print(f"hive endpoint refused a refresh: {exc}", file=sys.stderr)
    return exc.reply


def _handler(
    redis: "StoreClient",
    context: ssl.SSLContext | None,
    ledger_ca: str | None = None,
    signer: "Signer | Callable[[], Signer | None] | None" = None,
) -> type[BaseHTTPRequestHandler]:
    class Join(_TLSHandler):
        timeout = REQUEST_TIMEOUT_S
        tls = context

        def do_POST(self) -> None:
            if self.path != REFRESH_PATH:
                return self._answer(404, {"error": "not found"})
            credential = self._body().get("ledger_credential")
            if not isinstance(credential, str):
                return self._answer(400, {"error": BAD_REFRESH_BODY})
            from scripts.storage.errors import StoreGone, StoreSilent
            from scripts.swarm import gate_wait

            try:
                current = signer() if callable(signer) else signer
                grant = _grant(redis, credential, current)
                return self._answer(200, {**grant, "ledger_ca": ledger_ca} if ledger_ca else grant)
            except auth.HiveError as exc:
                shut = exc.__cause__
                if not isinstance(shut, (StoreSilent, StoreGone)):
                    return self._answer(403, {"error": _reply(exc)})
            except (StoreSilent, StoreGone) as exc:
                shut = exc
            if gate_wait.away(shut):
                return self._answer(503, {"error": STORE_STALLED})
            print(f"hive endpoint: its own store refuses it: {shut}", file=sys.stderr)
            return self._answer(403, {"error": STORE_SHUT})

        def _body(self) -> dict[str, Any]:
            try:
                length = int(self.headers.get("Content-Length") or 0)
                body: object = json.loads(self.rfile.read(length)) if length in range(MAX_BODY + 1) else None
            except ValueError:
                return {}
            return cast("dict[str, Any]", body) if isinstance(body, dict) else {}

        def _answer(self, status, body):
            payload = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def log_message(self, format, *args):
            pass

    return Join


class JoinServer(ThreadingHTTPServer):
    def __init__(self, address, handler):
        self._slots = threading.BoundedSemaphore(MAX_HANDLERS)
        self._admitted: set[int] = set()
        self._open: dict[int, tuple[float, socket.socket]] = {}
        self._lock = threading.Lock()
        super().__init__(address, handler)

    def process_request(self, request, client_address):
        while not self._slots.acquire(timeout=0.1):
            self.reap()
        with self._lock:
            self._admitted.add(id(request))
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._release(request)
            raise

    def process_request_thread(self, request, client_address):
        try:
            with self._lock:
                self._open[threading.get_ident()] = (time.monotonic() + REQUEST_DEADLINE_S, request.dup())
            super().process_request_thread(request, client_address)
        finally:
            with self._lock:
                entry = self._open.pop(threading.get_ident(), None)
                if entry is not None:
                    entry[1].close()
            if entry is None:
                self.shutdown_request(request)
            self._release(request)

    def _release(self, request):
        with self._lock:
            if id(request) not in self._admitted:
                return
            self._admitted.remove(id(request))
        self._slots.release()

    def reap(self) -> None:
        now = time.monotonic()
        with self._lock:
            for deadline, sock in self._open.values():
                if deadline <= now:
                    try:
                        sock.shutdown(socket.SHUT_RDWR)
                    except OSError:
                        pass

    def service_actions(self):
        self.reap()

    def handle_error(self, request, client_address):
        if not isinstance(sys.exc_info()[1], Dropped):
            super().handle_error(request, client_address)


def is_loopback(host: str | None) -> bool:
    try:
        return ipaddress.ip_address(socket.gethostbyname(host)).is_loopback
    except (OSError, TypeError, ValueError):
        return False


def make_server(
    redis: "StoreClient",
    host: str,
    port: int,
    tls: tuple[str, str] | None = None,
    ledger_ca: str | None = None,
    signer: "Signer | Callable[[], Signer | None] | None" = None,
) -> ThreadingHTTPServer:
    if tls is None and not is_loopback(host):
        raise auth.HiveError("a hive endpoint off loopback hands out credentials, so it needs --tls-cert and --tls-key")
    context = None
    if tls is not None:
        context = ssl.create_default_context(ssl.Purpose.CLIENT_AUTH)
        try:
            context.load_cert_chain(*tls)
        except (OSError, ssl.SSLError) as exc:
            raise auth.HiveError(f"the TLS certificate or key cannot be loaded ({exc})") from exc
    return JoinServer((host, port), _handler(redis, context, ledger_ca, signer))
