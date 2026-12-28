"""The host's warm ledger writer."""

import argparse
import json
import logging
import os
import secrets
import select
import signal
import socket
import socketserver
import subprocess
import sys
import threading
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from scripts.gates import talk
from scripts.scheduler.service import ROOT, revision
from scripts.swarm_ledger import ledger_server, ledger_tasks, ports
from scripts.swarm_ledger.api import routes
from scripts.swarm_ledger.repository import host_entries, postgres
from scripts.tick.adapters import database_ledger
from scripts.tick.adapters.writer_client import LANDINGS, NAMES, RAISED, connected, socket_path

CHECK_S = 5.0
PROBE_S = 1.0
READ_S = 10.0
COMMAND = "import sys; from scripts.swarm_ledger import run; sys.exit(run(sys.argv[1:]))"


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


def gather(slug: str, ops: list[dict[str, Any]]) -> None:
    """Keep what GitHub says of the landings the writes ``ops`` close, for those writes to take."""
    repository: Any = database_ledger.services().repository
    if repository.exists(slug):
        swarm: Any = ports.swarm()
        swarm.fresh_proof.gather_landings(slug, ledger_tasks.closed_tasks(repository.current(slug).state, ops))


def replied(asked: dict[str, Any]) -> tuple[int, bytes]:
    """The status and body of one request: the name the swarm holds an asked name under now, an empty answer once the
    landings a write is about to close were read on GitHub, else the in process ledger API answer."""
    if asked["path"] == NAMES:
        swarm: Any = ports.swarm()
        return 200, json.dumps({"name": swarm.naming.resolve_name(asked["payload"]["name"])}).encode()
    if asked["path"] == LANDINGS:
        gather(asked["slug"], asked["payload"]["ops"])
        return 200, b"{}"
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


def answered(where: Path) -> bool:
    """Whether a writer answers on ``where`` or is too busy to accept."""
    try:
        connected(PROBE_S, where).close()
    except TimeoutError:
        return True
    except OSError:
        return False
    return True


def owned(where: Path, inode: int) -> bool:
    """Whether ``where`` is still the socket file ``inode``, which no other writer replaced and nobody removed."""
    try:
        return where.stat().st_ino == inode
    except FileNotFoundError:
        return False


class WriterServer(socketserver.ThreadingUnixStreamServer):
    """A writer server that knows the inode of its own socket file."""

    inode = 0


def bound(where: Path, taking: bool = False) -> WriterServer | None:
    """The owner only writer server at ``where``, put there in one step; None while another writer answers there,
    unless ``taking`` its place."""
    if not taking and answered(where):
        return None
    staged = where.with_name(f"{where.name}.{secrets.token_hex(4)}")
    server = None
    try:
        previous = os.umask(0o177)
        try:
            server = WriterServer(str(staged), Answering)
        finally:
            os.umask(previous)
        server.inode = staged.stat().st_ino
        staged.replace(where)
    except BaseException:
        if server is not None:
            server.server_close()
        staged.unlink(missing_ok=True)
        raise
    return server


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
    with host_entries.saved_behind(copies) as worker:
        talk.worker = worker
        try:
            yield
        finally:
            talk.worker = None


def load_saved(repository: Any) -> None:
    """Load each ledger this host keeps a saved copy of, with the private copy its first write takes; one that fails
    is logged and loads at its first request."""
    copies: host_entries.Copies | None = repository.copies
    if copies is None:
        return
    with repository.snapshot() as stored:
        slugs: list[str] = [] if stored is None else stored.slugs()
    for slug in slugs:
        if not host_entries.path(copies.held, (copies.database, slug)).is_file():
            continue
        try:
            repository.current(slug).prepare()
        except Exception:
            logging.getLogger(__name__).exception("ledger %s was not loaded before the writer started", slug)


def refused(where: Path) -> int:
    """The exit code of a writer that finds another one answering on ``where``."""
    print(f"a ledger writer already answers on {where}", file=sys.stderr)
    return 1


def serve(where: Path, stopped: threading.Event, check_s: float = CHECK_S, ready: int | None = None) -> int:
    """Load this host's saved ledgers, then answer ledger requests on ``where`` until stopped or another writer takes
    the socket; with ``ready``, the write end of a pipe, take it from the writer there and then close ``ready``."""
    if ready is None and answered(where):
        return refused(where)
    repository: Any = database_ledger.services().repository
    with saving_behind(repository.copies):
        load_saved(repository)
        server = bound(where, taking=ready is not None)
        if server is None:
            return refused(where)
        listening = threading.Thread(target=server.serve_forever)
        listening.start()
        try:
            if ready is not None:
                os.close(ready)
            while not stopped.is_set() and owned(where, server.inode):
                ledger_server.scheduled_wait(check_s, timeout=check_s)
        finally:
            if owned(where, server.inode):
                where.unlink(missing_ok=True)
            server.shutdown()
            listening.join()
            server.server_close()
    return 0


def prepared() -> "subprocess.Popen[bytes]":
    """A writer process on the code the checkout holds now, once it answers or has ended."""
    closing, ready = os.pipe()
    command = [sys.executable, "-c", COMMAND, "writer", "serve", "--ready", str(ready)]
    with open(closing, "rb") as answers:
        try:
            writer = subprocess.Popen(command, cwd=ROOT, pass_fds=(ready,))
        finally:
            os.close(ready)
        answers.read()
    return writer


def supervise(where: Path, stopped: threading.Event, check_s: float = CHECK_S) -> int:
    """Keep a writer process answering on ``where`` until stopped or it ends, and return its exit code; once the
    checkout moves, start the next one beside it and end it when that one answers or has ended."""
    if answered(where):
        return refused(where)
    loaded = revision(ROOT)
    writer = prepared()
    while not stopped.is_set() and writer.poll() is None:
        ledger_server.scheduled_wait(check_s, timeout=check_s)
        if moved(loaded):
            loaded = revision(ROOT)
            following = prepared()
            writer.terminate()
            writer.wait()
            writer = following
    writer.terminate()
    return writer.wait()


def main() -> int:
    """``agentihooks ledger writer serve``: run this host's warm ledger writer, under a supervisor on a checkout."""
    parser = argparse.ArgumentParser(description="Run this host's warm ledger writer.")
    parser.add_argument("action", choices=["serve"])
    parser.add_argument("--ready", type=int, help=argparse.SUPPRESS)
    ready: int | None = parser.parse_args().ready
    postgres.serve_as("warm-writer")
    stopped = threading.Event()
    signal.signal(signal.SIGTERM, lambda signum, frame: stopped.set())
    if ready is None and revision(ROOT):
        return supervise(socket_path(), stopped)
    return serve(socket_path(), stopped, ready=ready)
