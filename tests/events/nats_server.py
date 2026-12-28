import asyncio
import json
import os
import re
import shutil
import socket
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager, nullcontext, suppress
from pathlib import Path
from typing import Any

import nats as nats_py
import pytest
from nats.errors import Error as NatsError
from nats.js.errors import APIError

from scripts.events import nats

REQUIRED_ENV = "NATS_SERVER_REQUIRED"
UNMATCHED_MSG_ID = "never-a-last-msg-id"
WRONG_LAST_MSG_ID = 10070
CLUSTER = "replicas"
READY_STREAM = "CLUSTER_READY"
LISTENING = "Listening for client connections on"
PORT_TAKEN = "address already in use"
LOG_LINES = 20
LATE_S = 1.0
MEMORY = Path("/dev/shm")
MEMORY_ROOM = 32 << 20
STORE_LIMIT = 1 << 40


def binary() -> str:
    found = shutil.which("nats-server")
    if found is None:
        if os.environ.get(REQUIRED_ENV) == "1":
            pytest.fail("nats-server is required on PATH")
        pytest.skip("nats-server is not on PATH")
    return found


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def closed_url() -> str:
    return f"nats://127.0.0.1:{free_port()}"


def _failed(what: str, log: Path | None) -> RuntimeError:
    lines = log.read_text(errors="replace").splitlines()[-LOG_LINES:] if log and log.exists() else []
    return RuntimeError("\n".join([f"nats-server {what}", *(["the last lines of its log:", *lines] if lines else [])]))


def wait_listening(port: int, process: subprocess.Popen, deadline_s: float = 10, log: Path | None = None) -> None:
    stop = time.monotonic() + deadline_s
    while time.monotonic() < stop:
        if process.poll() is not None:
            raise _failed(f"exited with {process.returncode}", log)
        try:
            if log is None or LISTENING in log.read_text(errors="replace"):
                socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
                return
        except OSError:
            pass
        time.sleep(0.02)
    raise _failed(f"did not listen on {port}", log)


@contextmanager
def on_free_port(command: Callable[[int], list[str]], log: Path) -> Iterator[int]:
    """Run the server `command` names for a free port and yield the port.

    Another process can take the port before the server does; for that reason alone a second port is tried.
    """
    for again in (True, False):
        port = free_port()
        with log.open("w") as out:
            process = subprocess.Popen(command(port), stdout=out, stderr=out)
        try:
            try:
                wait_listening(port, process, log=log)
            except RuntimeError as error:
                if again and PORT_TAKEN in str(error):
                    continue
                raise
            yield port
            return
        finally:
            process.terminate()
            process.wait(10)


def wait_logged(log: Path, text: str, deadline_s: float = 10) -> None:
    stop = time.monotonic() + deadline_s
    while time.monotonic() < stop:
        if log.exists() and text in log.read_text():
            return
        time.sleep(0.02)
    raise AssertionError(f"nats-server did not log {text!r} in {log}")


def _wait_url(ports: Path, process: subprocess.Popen, deadline_s: float = 10, log: Path | None = None) -> str:
    stop = time.monotonic() + deadline_s
    while time.monotonic() < stop:
        if process.poll() is not None:
            raise _failed(f"exited with {process.returncode}", log)
        try:
            return json.loads(ports.read_text())["nats"][0]
        except (FileNotFoundError, json.JSONDecodeError):
            time.sleep(0.02)
    raise _failed("did not publish its listener", log)


def durables(bus) -> list[str]:
    return sorted(info.name for info in bus._loop.run(bus._js.consumers_info(nats.EVENT_STREAM)))


def remembers(bus, subject: str, stream: str, event_id: str) -> bool:
    headers = {nats.MSG_ID: event_id, "Nats-Expected-Last-Msg-Id": UNMATCHED_MSG_ID}
    try:
        ack = bus._loop.run(bus._js.publish(subject, b"", stream=stream, headers=headers))
    except APIError as error:
        if error.err_code != WRONG_LAST_MSG_ID:
            raise
        return False
    return ack.duplicate


def wait_forgotten(bus, subject: str, stream: str, event_id: str, deadline_s: float = 10) -> None:
    stop = time.monotonic() + deadline_s
    while remembers(bus, subject, stream, event_id):
        if time.monotonic() >= stop:
            pytest.fail(f"{stream} still remembers message id {event_id!r} after {deadline_s}s")
        time.sleep(0.01)


@contextmanager
def storage(store: Path) -> Iterator[Path]:
    """Keep a server store on memory and copy it back after shutdown for a later restart."""
    room = shutil.disk_usage(MEMORY) if MEMORY.is_dir() else None
    if room is None or room.free < MEMORY_ROOM:
        yield store
        return
    with tempfile.TemporaryDirectory(dir=MEMORY, prefix="nats-", ignore_cleanup_errors=True) as folder:
        held = Path(folder) / store.name
        if store.exists():
            shutil.copytree(store, held)
        try:
            yield held
        finally:
            if held.exists():
                shutil.rmtree(store, ignore_errors=True)
                shutil.copytree(held, store)


@contextmanager
def running(
    store: Path, on_disk: bool = False, max_pending: int = 64 << 20, authorization: dict[str, Any] | None = None
) -> Iterator[str]:
    """Run a server on `store` and yield its url. A test that stores more than MEMORY_ROOM asks for `on_disk`.

    The server closes a connection for which more than `max_pending` bytes wait, 64 MiB unless a test asks otherwise."""
    executable = binary()
    ports = store.parent / f"{store.name}-ports"
    ports.mkdir(parents=True, exist_ok=True)
    config, log = ports / "server.conf", ports / "server.log"
    settings = {"jetstream": {"max_file_store": STORE_LIMIT}, "max_pending": max_pending}
    config.write_text(json.dumps(settings | ({"authorization": authorization} if authorization else {})))
    with nullcontext(store) if on_disk else storage(store) as held, log.open("w") as out:
        command = [executable, "-c", str(config), "-js", "-a", "127.0.0.1", "-p", "-1", "-sd", str(held)]
        process = subprocess.Popen([*command, "--ports_file_dir", str(ports)], stdout=out, stderr=out)
        try:
            yield _wait_url(ports / f"{Path(executable).name}_{process.pid}.ports", process, log=log)
        finally:
            process.terminate()
            process.wait(10)


def _replicated(url: str, size: int, deadline_s: float = 30) -> None:
    async def probe() -> None:
        client = await nats_py.connect(url)
        try:
            js = client.jetstream()
            stop = time.monotonic() + deadline_s
            while True:
                try:
                    await js.add_stream(name=READY_STREAM, subjects=[READY_STREAM.lower()], num_replicas=size)
                    await js.delete_stream(READY_STREAM)
                    return
                except NatsError:
                    if time.monotonic() >= stop:
                        raise
                    await asyncio.sleep(0.2)
        finally:
            await client.close()

    asyncio.run(probe())


def _held_port() -> socket.socket:
    """Return a socket bound to a free port and never listening, so no other bind takes the port while a server that
    sets SO_REUSEADDR, as nats-server does, still binds it."""
    hold = socket.socket()
    hold.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    hold.bind(("127.0.0.1", 0))
    return hold


class Servers(list[str]):
    """The client urls of the running servers of a cluster, in the order they were started."""

    def __init__(self, urls: list[str], processes: list[subprocess.Popen]) -> None:
        super().__init__(urls)
        self._processes = dict(zip(urls, processes, strict=True))

    def stop(self, url: str) -> list[str]:
        """Stop the server at `url` and return the urls of the others once a stream can hold a replica on each."""
        process = self._processes.pop(url)
        process.terminate()
        process.wait(10)
        self.remove(url)
        _replicated(self[0], len(self))
        return list(self)


def _carried(source: socket.socket, sink: socket.socket, late: str) -> None:
    interest = re.compile(rb"RS\+ (\S+ )?" + re.escape(late.encode()))
    unended = b""
    try:
        with suppress(OSError):
            while part := source.recv(1 << 16):
                if interest.search(unended + part):
                    time.sleep(LATE_S)
                unended = (unended + part).rpartition(b"\n")[2]
                sink.sendall(part)
    finally:
        for end in (source, sink):
            with suppress(OSError):
                end.shutdown(socket.SHUT_RDWR)
        source.close()


def _relayed(door: socket.socket, target: tuple[str, int], late: str) -> None:
    with suppress(OSError):
        while True:
            near, _ = door.accept()
            try:
                far = socket.create_connection(target)
            except OSError:
                near.close()
                continue
            for ends in ((near, far), (far, near)):
                threading.Thread(target=_carried, args=(*ends, late), daemon=True).start()


@contextmanager
def _relay(listen: str, late: str) -> Iterator[str]:
    """Yield an address that leads to `listen`, where the interest in a subject that starts with `late` arrives LATE_S
    later, with all that follows it on its connection."""
    host, _, port = listen.partition(":")
    with socket.create_server((host, 0)) as door:
        threading.Thread(target=_relayed, args=(door, (host, int(port)), late), daemon=True).start()
        try:
            yield f"{host}:{door.getsockname()[1]}"
        finally:
            door.shutdown(socket.SHUT_RDWR)


@contextmanager
def cluster(
    root: Path,
    size: int = 3,
    late: str = "",
    *,
    authorization: dict[str, Any] | None = None,
    on_disk: bool = False,
) -> Iterator[Servers]:
    """Run `size` routed JetStream servers and yield their client urls once a stream can hold a replica on each.

    A clustered JetStream server refuses to start without configured routes, so each server listens for routes on a
    held port and every server is given the route to all of them. With `late` the routes pass a relay, and a server
    hears LATE_S later that another one listens for a subject that starts with it. A test that stores more than
    MEMORY_ROOM asks for `on_disk`.
    """
    executable = binary()
    ports = root / "ports"
    ports.mkdir(parents=True, exist_ok=True)
    holds = [_held_port() for _ in range(size)]
    listens = [f"127.0.0.1:{hold.getsockname()[1]}" for hold in holds]
    processes: list[subprocess.Popen] = []
    held = nullcontext(root / "stores") if on_disk else storage(root / "stores")
    with held as stores, ExitStack() as relays:
        try:
            doors = [relays.enter_context(_relay(listen, late)) for listen in listens] if late else listens
            routes = [f"nats://{door}" for door in doors]
            for index, (listen, door) in enumerate(zip(listens, doors, strict=True)):
                config = root / f"server-{index}.conf"
                config.write_text(
                    json.dumps(
                        {
                            "server_name": f"{CLUSTER}-{index}",
                            "listen": "127.0.0.1:-1",
                            "ports_file_dir": str(ports),
                            "jetstream": {"store_dir": str(stores / f"store-{index}"), "max_file_store": STORE_LIMIT},
                            "cluster": {"name": CLUSTER, "listen": listen, "routes": routes}
                            | ({"advertise": door} if late else {}),
                        }
                        | ({"authorization": authorization} if authorization else {})
                    )
                )
                with (root / f"server-{index}.log").open("w") as out:
                    processes.append(subprocess.Popen([executable, "-c", str(config)], stdout=out, stderr=out))
            name = Path(executable).name
            urls = [
                _wait_url(ports / f"{name}_{process.pid}.ports", process, log=root / f"server-{index}.log")
                for index, process in enumerate(processes)
            ]
            ready_url = urls[0]
            if authorization:
                login = authorization["users"][0]
                ready_url = ready_url.replace("://", f"://{login['user']}:{login['password']}@")
            _replicated(ready_url, size)
            yield Servers(urls, processes)
        finally:
            for hold in holds:
                hold.close()
            for process in processes:
                process.terminate()
            for process in processes:
                process.wait(10)
