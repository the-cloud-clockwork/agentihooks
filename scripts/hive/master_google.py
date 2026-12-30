"""Hold the Google sign in of one master session in a process no other agent can open.

`session` is the holder a master's launcher runs its session under. It asks the hub for one OpenBao token, sealed to a
key it makes in memory, renews it while the session runs and revokes it when the session ends. The session gets no
token: `gws` hands its arguments, folder and streams to the holder, which runs the real program with a short lived
access token, and only for a process that descends from the session.
"""

import base64
import contextlib
import ctypes
import json
import os
import secrets
import select
import signal
import socket
import struct
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import replace
from hashlib import sha256
from http.client import HTTPException
from pathlib import Path
from types import FrameType
from typing import Any

from cryptography.hazmat.primitives.asymmetric.x25519 import X25519PrivateKey, X25519PublicKey
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305
from cryptography.hazmat.primitives.hashes import SHA256
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

from scripts import gws_credentials, openbao_kv
from scripts.events import factory
from scripts.events.config import BusConfig
from scripts.events.subjects import grant_request
from scripts.scheduler import process_interval
from scripts.swarm import store

SOCKET_ENV = "AGENTIHOOKS_MASTER_GOOGLE_SOCKET"
SEAL = b"agentihooks-master-google"
PR_SET_DUMPABLE = 4
ASK_S = 10
RENEW_S = 300.0
ACCEPT_RETRY_S = 1.0
CHUNK = 65536
GROUP_SIGNALS = (signal.SIGINT, signal.SIGQUIT, signal.SIGTERM, signal.SIGHUP)


class NoSignIn(RuntimeError):
    """This call gets no Google sign in; the message says why and holds no value."""


def _exit_status(code: int) -> int:
    return code if code >= 0 else 128 - code


def _reason(error: Exception) -> str:
    return str(error) or type(error).__name__


def log_path() -> Path:
    from hooks import config

    return Path(config.AGENTIHOOKS_HOME) / "logs" / "master-google" / f"{os.getpid()}.log"


def _state_path(slug: str, execution: str, generation: int) -> Path:
    from hooks import config

    name = sha256(f"{slug}/{execution}/{generation}".encode()).hexdigest()
    return Path(config.AGENTIHOOKS_HOME) / "master-google" / f"{name}.json"


def _alive(pid: int) -> bool:
    handle = os.pidfd_open(pid)
    try:
        return not select.select([handle], [], [], 0)[0]
    finally:
        os.close(handle)


def reported(report: dict[str, Any]) -> dict[str, Any]:
    try:
        path = _state_path(report["slug"], report["execution_id"], report["generation"])
        state = json.loads(path.read_text(encoding="utf-8"))
        if not 0 <= time.time() * 1000 - state["at"] < 3 * RENEW_S * 1000:
            return {}
        if not isinstance(state["pid"], int) or state["pid"] <= 0:
            return {}
        if not isinstance(state["count"], int) or state["count"] < 0:
            return {}
        error = state["error"]
        if not isinstance(error, str) or (error and not error.isidentifier()):
            return {}
        if state["status"] is not None and not isinstance(state["status"], int):
            return {}
        if not _alive(state["pid"]):
            return {}
        return {key: state[key] for key in ("count", "error", "status")}
    except (OSError, ValueError, TypeError, KeyError):
        return {}


def _log(event: str, error: Exception) -> None:
    record = {"at": int(time.time() * 1000), "event": event, "error": type(error).__name__}
    if isinstance(error, openbao_kv.OpenBaoError):
        record["status"] = error.status
    with contextlib.suppress(OSError):
        path = log_path()
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        if path.exists() and path.stat().st_size >= 1_048_576:
            path.replace(path.with_suffix(".log.1"))
        path.touch(mode=0o600, exist_ok=True)
        with path.open("a", encoding="utf-8") as target:
            target.write(json.dumps(record) + "\n")


def _hide() -> None:
    """Close this process's memory and environment to every other process of the user."""
    if ctypes.CDLL(None).prctl(PR_SET_DUMPABLE, 0, 0, 0, 0) != 0:
        raise NoSignIn("the holder could not close its memory to other processes")


def _opened(key: X25519PrivateKey, answer: Mapping[str, str], bound: str) -> str:
    """The token the hub sealed to key for the launch bound names."""
    theirs, sealed = (base64.b64decode(answer[part]) for part in ("key", "sealed"))
    salt = theirs + key.public_key().public_bytes_raw()
    secret = HKDF(SHA256(), 32, salt, SEAL).derive(key.exchange(X25519PublicKey.from_public_bytes(theirs)))
    return ChaCha20Poly1305(secret).decrypt(bytes(12), sealed, bound.encode()).decode()


def _granted(
    environ: Mapping[str, str], identified: Callable[[str, str, int], None] | None = None
) -> openbao_kv.OpenBao:
    """Ask the hub for the token of this launch on the hive's own subject."""
    url = environ.get(openbao_kv.URL_ENV)
    if not url:
        raise NoSignIn(f"{openbao_kv.URL_ENV} is missing")
    swarm, name = environ["AGENTIHOOKS_SWARM"], environ["AGENTIHOOKS_AGENT_NAME"]
    launched = store.connect().execution_registry.newest(swarm, [name])
    if not launched:
        raise NoSignIn(f"the swarm records no execution of {name}")
    agent = launched[0]
    if identified is not None:
        identified(swarm, agent.execution_id, agent.generation)
    key = X25519PrivateKey.generate()
    public = base64.b64encode(key.public_key().public_bytes_raw()).decode()
    asked = {"execution": agent.execution_id, "generation": agent.generation, "public_key": public}
    bus: Any = factory.open_bus(replace(BusConfig.from_environ(environ), provision=False, connect_s=ASK_S))
    try:
        data = bus.request(grant_request(swarm, agent.hive), json.dumps(asked).encode(), ASK_S * 1000)
    finally:
        bus.close()
    answer = json.loads(data)
    if not answer["ok"]:
        raise NoSignIn(answer["error"])
    bound = f"{swarm}/{agent.execution_id}/{agent.generation}"
    return openbao_kv.OpenBao(url, _opened(key, answer["result"], bound))


def _parent(pid: int) -> int:
    try:
        return int(Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()[1])
    except OSError:
        return 0


def _descends(pid: int, session: int) -> bool:
    while pid > 1 and pid != session:
        pid = _parent(pid)
    return pid == session


def _peer(conn: socket.socket) -> int:
    credentials = conn.getsockopt(socket.SOL_SOCKET, socket.SO_PEERCRED, struct.calcsize("3i"))
    return struct.unpack("3i", credentials)[0]


def _run(conn: socket.socket, asked: dict[str, Any], streams: list[int], token: str) -> int:
    """Run gws on the caller's streams and return its status; it ends when the caller goes away."""
    stdin, stdout, stderr = streams
    command = [str(gws_credentials.PROGRAM), *asked["args"]]
    env = {**os.environ, gws_credentials.TOKEN_ENV: token}
    with subprocess.Popen(command, env=env, cwd=asked["cwd"], stdin=stdin, stdout=stdout, stderr=stderr) as gws:
        ended = os.pidfd_open(gws.pid)
        try:
            watch = select.poll()
            watch.register(conn, 0)
            watch.register(ended, select.POLLIN)
            if ended not in dict(watch.poll()):
                gws.terminate()
        finally:
            os.close(ended)
        return _exit_status(gws.wait())


class Holder:
    """The one token of a session, or the reason it has none."""

    def __init__(self) -> None:
        self.reason = f"the hub gave no answer within {ASK_S} seconds"
        self._bao: openbao_kv.OpenBao | None = None
        self._identity: tuple[str, str, int] | None = None
        self._count = 0

    def _identify(self, slug: str, execution: str, generation: int) -> None:
        self._identity = slug, execution, generation

    def _keep(self, error: Exception | None) -> None:
        self._count = self._count + 1 if error is not None else 0
        if self._identity is None:
            return
        state = {
            "count": self._count,
            "error": type(error).__name__ if error is not None else "",
            "status": error.status if isinstance(error, openbao_kv.OpenBaoError) else None,
            "pid": os.getpid(),
            "at": int(time.time() * 1000),
        }
        try:
            path = _state_path(*self._identity)
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            pending = path.with_suffix(".tmp")
            pending.touch(mode=0o600, exist_ok=True)
            pending.write_text(json.dumps(state), encoding="utf-8")
            pending.replace(path)
        except OSError as exc:
            _log("state", exc)

    def ask(self, environ: Mapping[str, str]) -> str:
        """Ask for the token and return why there is none; a late answer still counts, but no launch waits for it."""
        asking = threading.Thread(target=self._ask, args=(environ,), daemon=True)
        asking.start()
        asking.join(ASK_S)
        if asking.is_alive():
            _log("grant", TimeoutError())
        return self.reason

    def _ask(self, environ: Mapping[str, str]) -> None:
        try:
            _hide()
            self._bao = _granted(environ, self._identify)
            self.reason = ""
        except Exception as exc:
            self.reason = _reason(exc)
            _log("grant", exc)

    def renew(self) -> None:
        """Extend the token's life; a renewal that fails is reported by its error's type alone, whose message may hold
        a value, and never raises, so the next one still runs."""
        if self._bao is None:
            return
        try:
            openbao_kv.renew_self(self._bao)
        except Exception as exc:
            _log("renew", exc)
            self._keep(exc)
        else:
            self._keep(None)

    def revoke(self) -> None:
        """End the token; the hub ends it too when the session's exit reaches it, so a failure here is left to that."""
        try:
            if self._bao is not None:
                with contextlib.suppress(openbao_kv.OpenBaoError, HTTPException):
                    openbao_kv.revoke_self(self._bao)
        finally:
            if self._identity is not None:
                with contextlib.suppress(OSError):
                    _state_path(*self._identity).unlink(missing_ok=True)

    def _access_token(self) -> str:
        if self._bao is None:
            raise NoSignIn(self.reason)
        if os.access(gws_credentials.PROGRAM, os.R_OK):
            raise NoSignIn(f"{gws_credentials.PROGRAM} is readable, so other agents could read its environment")
        record, _ = openbao_kv.read(self._bao, gws_credentials.RECORD)
        return gws_credentials.access_token(record)

    def _ran(self, conn: socket.socket, session: int, streams: list[int]) -> int:
        member = _descends(_peer(conn), session)
        conn.settimeout(ASK_S)
        data, received, _, _ = socket.recv_fds(conn, CHUNK, 3)
        streams.extend(received)
        while chunk := conn.recv(CHUNK):
            data += chunk
        conn.settimeout(None)
        if not member:
            raise NoSignIn("this process is not part of the master's session")
        return _run(conn, json.loads(data), streams, self._access_token())

    def answer(self, conn: socket.socket, session: int) -> None:
        """Run the gws call of one connection, or answer why it gets no sign in."""
        streams: list[int] = []
        with conn:
            try:
                reply: dict[str, object] = {"status": self._ran(conn, session, streams)}
            except Exception as exc:
                reply = {"reason": _reason(exc)}
            finally:
                for stream in streams:
                    os.close(stream)
            with contextlib.suppress(OSError):
                conn.sendall(json.dumps(reply).encode())

    def serve(self, server: socket.socket, session: int) -> None:
        """Answer each caller on a thread of its own until the server closes; one it fails to take is reported and the
        next one is still answered."""
        while True:
            try:
                conn, _ = server.accept()
                threading.Thread(target=self.answer, args=(conn, session), daemon=True).start()
            except Exception as exc:
                if server.fileno() < 0:
                    return
                _log("accept", exc)
                time.sleep(ACCEPT_RETRY_S)


def _outlive(number: int, frame: FrameType | None) -> None:
    """The session gets a signal to the group itself; the holder waits for its end to revoke the token."""


def session(command: list[str]) -> int:
    """Run the session's command beside its holder and return its exit status as a shell reports it."""
    holder = Holder()
    holder.ask(os.environ)
    for number in GROUP_SIGNALS:
        signal.signal(number, _outlive)
    name = f"agentihooks-master-google-{secrets.token_hex(8)}"
    renewal = process_interval.Interval(holder.renew, every=RENEW_S)
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as server:
        server.bind(f"\0{name}")
        server.listen()
        try:
            child = subprocess.Popen(command, env={**os.environ, SOCKET_ENV: name})
            renewal.start()
            threading.Thread(target=holder.serve, args=(server, child.pid), daemon=True).start()
            os.waitid(os.P_PID, child.pid, os.WEXITED | os.WNOWAIT)
        finally:
            renewal.signal_stop()
            holder.revoke()
        return _exit_status(child.wait())


def gws(args: list[str]) -> int:
    """Run one gws command through the session's holder, or with no sign in when the holder gives none."""
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
        try:
            conn.connect(f"\0{os.environ[SOCKET_ENV]}")
            asked = json.dumps({"args": args, "cwd": os.getcwd()}).encode()
            conn.sendall(asked[socket.send_fds(conn, [asked[:CHUNK]], [0, 1, 2]) :])
            conn.shutdown(socket.SHUT_WR)
            answer: dict[str, Any] = json.loads(b"".join(iter(lambda: conn.recv(CHUNK), b"")))
        except (OSError, ValueError) as exc:
            answer = {"reason": f"the holder did not answer: {_reason(exc)}"}
    if "status" in answer:
        return answer["status"]
    print(f"gws: no Google sign in: {answer['reason']}", file=sys.stderr, flush=True)
    os.execv(gws_credentials.PROGRAM, [str(gws_credentials.PROGRAM), *args])


def main(argv: list[str] | None = None) -> int:
    action, _, *rest = sys.argv[1:] if argv is None else argv
    return {"session": session, "gws": gws}[action](rest)


if __name__ == "__main__":
    raise SystemExit(main())
