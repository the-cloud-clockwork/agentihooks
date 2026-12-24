"""The host's warm ledger writer."""

import argparse
import json
import os
import select
import signal
import socket
import socketserver
import sys
import threading
from collections.abc import Generator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from scripts.gates import talk
from scripts.scheduler.service import ROOT, revision
from scripts.swarm_ledger import ledger_server, ports
from scripts.swarm_ledger.api import routes
from scripts.swarm_ledger.repository import host_entries, postgres
from scripts.tick.adapters import database_ledger
from scripts.tick.adapters.writer_client import NAMES, RAISED, connected, socket_path

CHECK_S = 5.0
PROBE_S = 1.0
READ_S = 10.0


def raised(exc: Exception) -> bytes:
    """The reply that carries ``exc``, an error the in process call raised, back to the caller."""
    kind = type(exc)
    carried = {"module": kind.__module__, "name": kind.__qualname__, "args": list(exc.args)}
    return RAISED + b"\n" + json.dumps(carried, default=str).encode()


def abandon_on_hang_up(sock: socket.socket, answered: int, export: postgres.Export) -> None:
    """Abandon ``export`` once the caller on ``sock`` hangs up, unless its answer ends first and closes the write end
    of the pipe whose read end is ``answered``."""
    poller = select.poll()
    poller.register(sock, select.POLLHUP)
    poller.register(answered)
    if any(fd == sock.fileno() for fd, _ in poller.poll()):
        export.abandon()


@contextmanager
def watched(sock: socket.socket, path: str) -> Generator[None]:
    """Run an export answer so its database work stops once the caller on ``sock`` hangs up; run any other request
    as it is."""
    if not routes.export_path(path):
        yield
        return
    export = postgres.Export()
    answered, answering = os.pipe()
    watcher = threading.Thread(target=abandon_on_hang_up, args=(sock, answered, export))
    watcher.start()
    try:
        with postgres.exporting(export):
            yield
    finally:
        os.close(answering)
        watcher.join()
        os.close(answered)


def replied(asked: dict[str, Any]) -> tuple[int, bytes]:
    """The status and body of one request: the name the swarm holds an asked name under now, else the in process
    ledger API answer."""
    if asked["path"] == NAMES:
        swarm: Any = ports.swarm()
        return 200, json.dumps({"name": swarm.naming.resolve_name(asked["payload"]["name"])}).encode()
    _, status, body = database_ledger.replied(asked["slug"], asked["path"], asked["payload"], asked["headers"])
    return status, body


class Answering(socketserver.StreamRequestHandler):
    """One ledger API request on the writer socket, answered as the caller it names."""

    timeout = READ_S

    def handle(self) -> None:
        """Reply with the in process answer's status line and body, or with the error the in process call raises."""
        sent = self.rfile.read()
        if not sent:
            return
        asked = json.loads(sent)
        with database_ledger.acting(asked["principal"]), watched(self.connection, asked["path"]):
            try:
                status, body = replied(asked)
            except Exception as exc:
                self.wfile.write(raised(exc))
                raise
        self.wfile.write(b"%d\n" % status + body)


def bound(where: Path) -> socketserver.ThreadingUnixStreamServer | None:
    """The owner only writer server at ``where``, None while another writer answers there or is too busy to accept."""
    try:
        connected(PROBE_S, where).close()
        return None
    except TimeoutError:
        return None
    except OSError:
        where.unlink(missing_ok=True)
    previous = os.umask(0o177)
    try:
        return socketserver.ThreadingUnixStreamServer(str(where), Answering)
    finally:
        os.umask(previous)


def moved(loaded: str) -> bool:
    """Whether the checkout this writer runs from moved off the revision it started on."""
    current = revision(ROOT)
    if not current or current == loaded:
        return False
    print(f"the ledger writer {os.getpid()} restarts: the checkout moved from {loaded} to {current}", file=sys.stderr)
    return True


@contextmanager
def saving_behind(copies: host_entries.Copies | None) -> Generator[None]:
    """Save and drop host copies and count talk on one worker inside, in order, and finish the queued ones before
    leaving."""
    with ThreadPoolExecutor(1, thread_name_prefix="ledger-copy") as worker:
        talk.worker = worker
        if copies is not None:
            copies.worker = worker
        try:
            yield
        finally:
            talk.worker = None
            if copies is not None:
                copies.worker = None


def serve(where: Path, stopped: threading.Event, check_s: float = CHECK_S) -> int:
    """Answer ledger requests on ``where`` until stopped or the checkout moves."""
    server = bound(where)
    if server is None:
        print(f"a ledger writer already answers on {where}", file=sys.stderr)
        return 1
    try:
        loaded = revision(ROOT)
        repository: Any = database_ledger.services().repository
        with saving_behind(repository.copies):
            listening = threading.Thread(target=server.serve_forever)
            listening.start()
            try:
                while not stopped.is_set() and not moved(loaded):
                    ledger_server.scheduled_wait(check_s, timeout=check_s)
            finally:
                server.shutdown()
                listening.join()
                server.server_close()
    finally:
        where.unlink(missing_ok=True)
        server.server_close()
    return 0


def main() -> int:
    """``agentihooks ledger writer serve``: run this host's warm ledger writer."""
    parser = argparse.ArgumentParser(description="Run this host's warm ledger writer.")
    parser.add_argument("action", choices=["serve"])
    parser.parse_args()
    postgres.serve_as("warm-writer")
    stopped = threading.Event()
    signal.signal(signal.SIGTERM, lambda signum, frame: stopped.set())
    return serve(socket_path(), stopped)
