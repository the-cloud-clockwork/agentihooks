"""Only the session of a launched master reads the Google record, through a holder no other process can open.

Each launch here is a launcher init-agent writes, run by bash. The fixture World answers as the hub, as OpenBao and as
Google's token endpoint; the hub's answer is sealed by the hub's own code.
"""

import base64
import json
import os
import select
import shutil
import signal
import socket
import subprocess
import sys
import threading
from collections.abc import Callable, Iterator
from contextlib import suppress
from dataclasses import dataclass, field
from email.message import Message
from http.client import IncompleteRead
from http.server import BaseHTTPRequestHandler
from io import BytesIO
from pathlib import Path
from typing import Any
from unittest.mock import Mock
from urllib.error import HTTPError
from urllib.parse import parse_qs

import pytest
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from scripts import init_agent, openbao_kv
from scripts.hive import master_google
from scripts.hub import master_grants
from scripts.scheduler.process_interval import Interval
from tests.joined_server import JoinedServer

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
SOCKET_ENV = "AGENTIHOOKS_MASTER_GOOGLE_SOCKET"
MODULE = "scripts.hive.master_google"
GRANTED = "made-up-openbao-value"
SHORT_LIVED = "made-up-google-value"
LASTING = "made-up-lasting-value"
HIDDEN = (GRANTED, SHORT_LIVED, LASTING)
WAIT_S = 60
SHOW = 'printf %s "$GOOGLE_WORKSPACE_CLI_TOKEN"'

PATCHES = """
import os, sys, threading
if "scripts.hive.master_google" in sys.orig_argv:
    from types import SimpleNamespace
    from pathlib import Path
    from scripts import gws_credentials
    from scripts.events import factory
    from scripts.scheduler import process_interval
    from scripts.swarm import store
    agent = SimpleNamespace(execution_id="execution-1", generation=3, hive="hive-a")
    named = lambda slug, names: [agent] if (slug, names) == ("rig", ["master@1-1"]) else []
    stuck = threading.Event().wait if "WORLD_STUCK" in os.environ else lambda: None
    store.connect = lambda: stuck() or SimpleNamespace(execution_registry=SimpleNamespace(newest=named))
    def world(config):
        import world_bus
        return world_bus.open_bus(config)
    factory.BACKENDS["memory"] = world
    gws_credentials.TOKEN_URL = os.environ["WORLD_URL"] + "/google"
    gws_credentials.PROGRAM = Path(os.environ["WORLD_GWS"])
    interval = process_interval.Interval
    process_interval.Interval = lambda callback, *, every: interval(callback, every=0.05)
"""

BUS = """
import os, urllib.request
from types import SimpleNamespace

def request(subject, data, timeout_ms):
    url = f"{os.environ['WORLD_URL']}/hub/{subject}"
    with urllib.request.urlopen(urllib.request.Request(url, data=data), timeout=timeout_ms / 1000) as answer:
        return answer.read()

def open_bus(config):
    return SimpleNamespace(request=request, close=lambda: None)
"""

SESSION = """
import json, os, subprocess, sys, urllib.request
from pathlib import Path

def above(pid):
    found = []
    while pid > 1:
        found.append([pid, Path(f"/proc/{pid}/cmdline").read_text().split(chr(0))])
        pid = int(Path(f"/proc/{pid}/stat").read_text().rpartition(")")[2].split()[1])
    return found

seen = {"environ": dict(os.environ), "above": above(os.getppid()), "pid": os.getpid(), "calls": []}
for args in json.loads(os.environ["WORLD_CALLS"]):
    call = subprocess.run([sys.executable, "-P", "-m", "scripts.hive.master_google", "gws", "--", *args],
                          capture_output=True, text=True, input="typed")
    seen["calls"].append([call.returncode, call.stdout, call.stderr])
for step in ("seen", "release"):
    urllib.request.urlopen(f"{os.environ['WORLD_URL']}/{step}", data=json.dumps(seen).encode()).read()
sys.exit(7)
"""


def _record() -> dict[str, str]:
    key, nonce = bytes(range(32)), bytes(range(12))
    plain = {"type": "authorized_user", "client_id": "id-1", "client_secret": "s-1", "refresh_token": LASTING}
    sealed = nonce + AESGCM(key).encrypt(nonce, json.dumps(plain).encode(), None)
    return {
        "client_secret": "{}",
        "encryption_key": base64.b64encode(key).decode() + "\n",
        "credentials_enc_b64": base64.b64encode(sealed).decode(),
    }


@dataclass
class World:
    refusal: str = ""
    accepting: bool = True
    asked: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    bao: list[str] = field(default_factory=list)
    google: list[dict[str, list[str]]] = field(default_factory=list)
    seen: dict[str, Any] = field(default_factory=dict)
    ready: threading.Event = field(default_factory=threading.Event)
    release: threading.Event = field(default_factory=threading.Event)
    renewed: threading.Event = field(default_factory=threading.Event)

    def hub(self, subject: str, data: bytes) -> dict[str, Any]:
        asked = json.loads(data)
        self.asked.append((subject, asked))
        if self.refusal:
            return {"ok": False, "error": self.refusal}
        bound = f"{subject.split('.')[1]}/{asked['execution']}/{asked['generation']}"
        return {"ok": True, "result": master_grants._sealer(asked["public_key"], bound)(GRANTED)}

    def openbao(self, path: str, token: str | None) -> dict[str, Any] | None:
        self.bao.append(path)
        if not self.accepting or token != GRANTED:
            return None
        if path == "auth/token/renew-self":
            self.renewed.set()
        return {"data": {"data": _record(), "metadata": {"version": 1}}} if path == "secret/data/gws" else {}

    def answer(self, path: str, token: str | None, body: bytes) -> dict[str, Any] | None:
        area, _, rest = path.strip("/").partition("/")
        if area == "hub":
            return self.hub(rest, body)
        if area == "v1":
            return self.openbao(rest, token)
        if area == "google":
            self.google.append(parse_qs(body.decode()))
            return {"access_token": SHORT_LIVED, "expires_in": 3599}
        if area == "seen":
            self.seen = json.loads(body)
            self.ready.set()
        else:
            self.release.wait(WAIT_S)
        return {}


@pytest.fixture
def world() -> Iterator[tuple[World, str]]:
    found = World()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:
            body = self.rfile.read(int(self.headers["Content-Length"] or 0))
            answer = found.answer(self.path, self.headers["X-Vault-Token"], body)
            self.send_response(403 if answer is None else 200)
            self.end_headers()
            self.wfile.write(json.dumps({"errors": ["permission denied"]} if answer is None else answer).encode())

        do_GET = do_POST

        def log_message(self, format: str, *args: object) -> None:
            return

    server = JoinedServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield found, f"http://127.0.0.1:{server.server_port}"
    found.release.set()
    server.shutdown()
    server.server_close()


@dataclass
class Launch:
    text: str
    env: dict[str, str]
    process: subprocess.Popen[str]
    world: World

    def seen(self) -> dict[str, Any]:
        assert self.world.ready.wait(WAIT_S), "the session never started"
        return self.world.seen

    def end(self) -> tuple[int, str]:
        """The status the launcher recorded for the session, and everything it printed."""
        self.world.release.set()
        out, err = self.process.communicate(timeout=WAIT_S)
        assert self.process.returncode == 0, err
        record = next((Path(self.env["AGENTIHOOKS_HOME"]) / "session-exits").glob("*.json"))
        return json.loads(record.read_text())["exit_status"], out + err

    def holder(self) -> int:
        return next(pid for pid, argv in self.seen()["above"] if MODULE in argv)


Start = Callable[..., Launch]


@pytest.fixture
def start(tmp_path: Path, world: tuple[World, str], monkeypatch: pytest.MonkeyPatch) -> Iterator[Start]:
    found, url = world
    patches = tmp_path / "patches"
    patches.mkdir()
    (patches / "sitecustomize.py").write_text(PATCHES)
    (patches / "world_bus.py").write_text(BUS)
    session = tmp_path / "session.py"
    session.write_text(SESSION)
    gws = tmp_path / "gws-program"
    shutil.copy(shutil.which("bash") or "/bin/bash", gws)
    gws.chmod(0o111)
    monkeypatch.setattr(init_agent, "_agent_command", lambda *args: ([sys.executable, str(session)], ""))
    monkeypatch.setattr(init_agent, "LAUNCH_GRACE_S", 0)
    started: list[Launch] = []

    def launch(lane: str = "master", calls: tuple[tuple[str, ...], ...] = (), **extra: str) -> Launch:
        dropped = ("HIVE_", "OPENBAO_", "GOOGLE_", "AGENTIHOOKS_")
        env = {
            **{name: value for name, value in os.environ.items() if not name.startswith(dropped)},
            "HOME": str(tmp_path),
            "AGENTIHOOKS_HOME": str(tmp_path / "state"),
            "XDG_RUNTIME_DIR": str(tmp_path),
            "SHELL": "/bin/true",
            "PYTHONPATH": os.pathsep.join((str(patches), str(ROOT))),
            "AGENTIHOOKS_SWARM": "rig",
            "AGENTIHOOKS_SWARM_LANE": lane,
            "AGENTIHOOKS_AGENT_NAME": "master@1-1",
            "AGENTIHOOKS_BUS": "memory",
            "HIVE_MASTER_SERVICES": "openbao gws",
            "OPENBAO_URL": url,
            "WORLD_URL": url,
            "WORLD_GWS": str(gws),
            "WORLD_CALLS": json.dumps(calls),
            **extra,
        }
        launcher, _ = init_agent._write_launcher(tmp_path, "fixture", "", [], env)
        text = launcher.read_text()
        process = subprocess.Popen(
            ["bash", str(launcher)],
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
        )
        started.append(Launch(text, env, process, found))
        return started[-1]

    yield launch
    found.release.set()
    for one in started:
        if one.process.poll() is None:
            one.process.kill()
        one.process.communicate(timeout=WAIT_S)


def _commands(folder: Path) -> list[str]:
    """The command line of every running process that names the folder."""
    found: list[str] = []
    for path in Path("/proc").glob("[0-9]*/cmdline"):
        with suppress(OSError):
            found.append(path.read_bytes().replace(b"\0", b" ").decode(errors="replace"))
    return [line for line in found if str(folder) in line]


def _written(pipe: Path) -> str:
    """What the first writer of a named pipe wrote, for as long as a session may take."""
    with os.fdopen(os.open(pipe, os.O_RDONLY | os.O_NONBLOCK)) as reader:
        assert select.select([reader], [], [], WAIT_S)[0], "gws never ran"
        return reader.read()


def _openable(path: str) -> bool:
    """Whether another process of this user opens the file."""
    code = f"open({path!r}, 'rb').close()"
    return subprocess.run([sys.executable, "-c", code], capture_output=True, check=False).returncode == 0


@pytest.mark.feature("master-google-launch")
def test_a_worker_launch_makes_no_request_and_has_no_token_holder_or_socket(
    start: Start, world: tuple[World, str], tmp_path: Path
) -> None:
    worker = start("eng")
    seen = worker.seen()
    running = _commands(tmp_path)
    status, printed = worker.end()

    assert status == 7
    assert world[0].asked == world[0].bao == world[0].google == []
    assert SOCKET_ENV not in seen["environ"]
    assert running
    assert not any(MODULE in line for line in running)
    assert MODULE not in worker.text
    assert not any(value in json.dumps(seen) + printed for value in HIDDEN)


@pytest.mark.feature("master-google-launch")
def test_a_master_launch_gets_one_token_and_runs_gws_with_a_short_lived_one(
    start: Start, world: tuple[World, str], tmp_path: Path
) -> None:
    master = start(calls=(("-c", SHOW), ("-c", "read -r line; echo $line $PWD; echo said >&2; exit 5")))
    seen = master.seen()

    assert seen["calls"] == [[0, SHORT_LIVED, ""], [5, f"typed {tmp_path}\n", "said\n"]]
    [(subject, asked)] = world[0].asked
    assert subject == "grants.rig.hive-a"
    assert asked.keys() == {"execution", "generation", "public_key"}
    assert (asked["execution"], asked["generation"]) == ("execution-1", 3)
    assert world[0].google[0] == {
        "client_id": ["id-1"],
        "client_secret": ["s-1"],
        "refresh_token": [LASTING],
        "grant_type": ["refresh_token"],
    }
    assert world[0].bao.count("secret/data/gws") == 2, "the record is read on each use"
    assert world[0].renewed.wait(WAIT_S), "the token is renewed while the session lives"
    assert "auth/token/revoke-self" not in world[0].bao

    assert master.end()[0] == 7
    assert world[0].bao.count("auth/token/revoke-self") == 1
    assert len(world[0].asked) == 1


@pytest.mark.feature("master-google-launch")
def test_a_process_outside_the_session_is_refused(start: Start, world: tuple[World, str]) -> None:
    master = start()
    env = {**master.env, SOCKET_ENV: master.seen()["environ"][SOCKET_ENV]}
    command = [sys.executable, "-P", "-m", MODULE, "gws", "--", "-c", f"{SHOW}; exit 9"]
    outside = subprocess.run(command, env=env, capture_output=True, text=True, timeout=WAIT_S, check=False)

    assert (outside.returncode, outside.stdout) == (9, "")
    assert outside.stderr == "gws: no Google sign in: this process is not part of the master's session\n"
    assert "secret/data/gws" not in world[0].bao
    assert world[0].google == []


@pytest.mark.feature("local-servers-ask-for-a-secret")
def test_a_caller_of_the_other_container_is_refused_with_its_request_unparsed_and_no_token_used(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The kernel gives a peer of another process namespace the number 0."""
    holder = master_google.Holder()
    token, run = Mock(), Mock()
    monkeypatch.setattr(master_google, "_peer", lambda conn: 0)
    monkeypatch.setattr(master_google, "_run", run)
    monkeypatch.setattr(holder, "_access_token", token)
    ours, theirs = socket.socketpair()
    with theirs:
        socket.send_fds(theirs, [b"not even a request"], [0, 1, 2])
        theirs.shutdown(socket.SHUT_WR)
        holder.answer(ours, os.getpid())
        reply = json.loads(theirs.recv(master_google.CHUNK))
    assert reply == {"reason": "this process is not part of the master's session"}
    token.assert_not_called()
    run.assert_not_called()


@pytest.mark.feature("master-google-launch")
def test_no_other_process_of_the_user_opens_the_holder_or_the_gws_it_runs(start: Start, tmp_path: Path) -> None:
    pipe = tmp_path / "pipe"
    os.mkfifo(pipe)
    master = start(calls=(("-c", f"echo $$ > {pipe}; read -r line < {pipe}"),))
    gws = int(_written(pipe))
    private = [_openable(f"/proc/{gws}/{name}") for name in ("environ", "mem")]
    pipe.write_text("go\n")
    holder = master.holder()

    assert private == [False, False]
    assert not any(_openable(f"/proc/{holder}/{name}") for name in ("environ", "mem", "maps"))
    assert _openable(f"/proc/{master.seen()['pid']}/environ"), "the check itself opens a plain process"


@pytest.mark.feature("master-google-launch")
def test_no_token_reaches_the_disk_an_argument_or_the_session(start: Start, tmp_path: Path) -> None:
    def files() -> dict[Path, str]:
        found = [path for path in tmp_path.rglob("*") if path.is_file() and path.name != "gws-program"]
        return {path: path.read_text(errors="replace") for path in found}

    master = start(calls=(("-c", "exit 0"),))
    seen = master.seen()
    running = " ".join(_commands(tmp_path))
    held = files()
    status, printed = master.end()
    held |= files()

    assert status == 7
    assert MODULE in running
    assert len(held) > 3
    for value in HIDDEN:
        assert value not in json.dumps(seen["environ"])
        assert value not in running
        assert value not in printed
        assert not any(value in text for text in held.values())
    assert not (tmp_path / ".config").exists()


@pytest.mark.feature("master-google-launch")
@pytest.mark.parametrize(
    ("refusal", "url", "reason"),
    [
        ("not configured", None, "not configured"),
        ("execution execution-1 is not launching", None, "execution execution-1 is not launching"),
        ("", "", "OPENBAO_URL is missing"),
    ],
)
def test_a_refused_grant_still_starts_the_master_and_names_the_reason(
    start: Start, world: tuple[World, str], refusal: str, url: str | None, reason: str, tmp_path: Path
) -> None:
    world[0].refusal = refusal
    master = start(calls=(("-c", f"{SHOW}; exit 4"),), **({} if url is None else {"OPENBAO_URL": url}))
    seen = master.seen()
    status, printed = master.end()

    assert status == 7
    assert "this master has no Google sign in:" not in printed
    logs = list((tmp_path / "state" / "logs" / "master-google").glob("*.log"))
    assert len(logs) == 1
    assert json.loads(logs[0].read_text().splitlines()[0])["event"] == "grant"
    assert seen["calls"] == [[4, "", f"gws: no Google sign in: {reason}\n"]]
    assert world[0].bao == []


@pytest.mark.feature("master-google-launch")
def test_a_store_that_never_answers_does_not_hold_the_launch(start: Start, tmp_path: Path) -> None:
    master = start(calls=(("-c", f"{SHOW}; exit 4"),), WORLD_STUCK="1")
    seen = master.seen()
    status, printed = master.end()

    assert status == 7
    assert printed == ""
    logs = list((tmp_path / "state" / "logs" / "master-google").glob("*.log"))
    assert len(logs) == 1
    assert json.loads(logs[0].read_text().splitlines()[0])["error"] == "TimeoutError"
    assert seen["calls"] == [[4, "", "gws: no Google sign in: the hub gave no answer within 10 seconds\n"]]


@pytest.mark.feature("master-google-launch")
@pytest.mark.parametrize("error", [IncompleteRead(b""), TimeoutError("timed out")])
def test_a_broken_answer_of_openbao_ends_neither_the_renewal_nor_the_session(error: Exception) -> None:
    opener = Mock(side_effect=error)
    holder = master_google.Holder()
    holder._bao = openbao_kv.OpenBao("http://bao", GRANTED, opener)
    holder.renew()
    holder.revoke()
    assert opener.call_count == 2


@pytest.mark.feature("master-google-launch")
def test_a_renewal_that_failed_is_reported_without_its_message_and_the_next_one_runs(
    capfd: pytest.CaptureFixture[str],
) -> None:
    from hooks import config

    class Cut(BytesIO):
        def read(self, *_: object) -> bytes:
            raise TimeoutError(GRANTED)

    failures: list[Exception] = [HTTPError("http://bao", 502, "Bad Gateway", Message(), Cut())]
    renewed = threading.Event()

    def opener(request: object, timeout: float) -> BytesIO:
        if failures:
            raise failures.pop()
        renewed.set()
        return BytesIO(b"{}")

    holder = master_google.Holder()
    holder._bao = openbao_kv.OpenBao("http://bao", GRANTED, opener)
    renewal = Interval(holder.renew, every=0.01)
    renewal.start()
    assert renewed.wait(10), "no renewal ran after the failed one"
    renewal.close()
    assert capfd.readouterr() == ("", "")
    log = Path(config.AGENTIHOOKS_HOME) / "logs" / "master-google" / f"{os.getpid()}.log"
    line = json.loads(log.read_text().splitlines()[-1])
    assert line["event"] == "renew"
    assert line["error"] == "TimeoutError"
    assert GRANTED not in log.read_text()


@pytest.mark.feature("master-google-accept-survives-errors")
def test_a_failed_accept_is_reported_and_the_next_caller_is_answered_until_the_server_closes(
    monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    caller = object()
    failures = [OSError(24, "Too many open files"), (caller, None), OSError(9, "Bad file descriptor")]
    server = Mock(accept=Mock(side_effect=failures), fileno=Mock(side_effect=[3, -1]))
    answered = threading.Event()
    calls: list[tuple[object, int]] = []
    pauses: list[float] = []

    def answer(conn: object, session: int) -> None:
        calls.append((conn, session))
        answered.set()

    holder = master_google.Holder()
    monkeypatch.setattr(holder, "answer", answer)
    monkeypatch.setattr("time.sleep", pauses.append)
    holder.serve(server, 7)
    assert answered.wait(WAIT_S)
    assert calls == [(caller, 7)]
    assert pauses == [master_google.ACCEPT_RETRY_S]
    from hooks import config

    assert capfd.readouterr() == ("", "")
    log = Path(config.AGENTIHOOKS_HOME) / "logs" / "master-google" / f"{os.getpid()}.log"
    line = json.loads(log.read_text().splitlines()[-1])
    assert line["event"] == "accept"
    assert line["error"] == "OSError"


@pytest.mark.feature("master-google-launch")
def test_a_token_that_ended_reads_nothing_more(start: Start, world: tuple[World, str]) -> None:
    world[0].accepting = False
    master = start(calls=(("-c", f"{SHOW}; exit 4"),))
    [[code, out, err]] = master.seen()["calls"]

    assert (code, out) == (4, "")
    assert "permission denied" in err
    assert world[0].google == []
    assert master.end()[0] == 7, "a failed revoke does not change the status of the session"


@pytest.mark.feature("master-google-launch")
def test_a_gws_program_others_can_read_gets_no_token(start: Start, world: tuple[World, str], tmp_path: Path) -> None:
    (tmp_path / "gws-program").chmod(0o755)
    master = start(calls=(("-c", f"{SHOW}; exit 4"),))
    [[code, out, err]] = master.seen()["calls"]

    assert (code, out) == (4, "")
    assert "other agents could read its environment" in err
    assert world[0].google == []


@pytest.mark.feature("master-google-launch")
def test_a_signal_to_the_session_group_ends_the_session_and_its_token(start: Start, world: tuple[World, str]) -> None:
    master = start()
    os.killpg(os.getpgid(master.holder()), signal.SIGTERM)

    assert master.end()[0] == 128 + signal.SIGTERM
    assert world[0].bao.count("auth/token/revoke-self") == 1


@pytest.mark.feature("master-google-launch")
@pytest.mark.parametrize(("lane", "declared"), [("master", ""), ("master", "openbao claude-login"), ("eng", "gws")])
def test_a_launch_that_needs_no_holder_keeps_its_command(start: Start, lane: str, declared: str) -> None:
    plain = start(lane, HIVE_MASTER_SERVICES=declared)
    seen = plain.seen()

    assert MODULE not in plain.text
    assert not any(MODULE in argv for _, argv in seen["above"])
    assert SOCKET_ENV not in seen["environ"]
    assert plain.end()[0] == 7


@pytest.mark.feature("master-google-launch")
def test_a_token_renews_and_revokes_itself() -> None:
    calls: list[tuple[str, str, str | None]] = []

    class Answer:
        def __enter__(self) -> "Answer":
            return self

        def __exit__(self, *raised: object) -> None:
            return

        def read(self) -> bytes:
            return b""

    def opener(request: Any, timeout: float) -> Answer:
        calls.append((request.get_method(), request.full_url, request.get_header("X-vault-token")))
        return Answer()

    bao = openbao_kv.OpenBao("http://bao", GRANTED, opener)
    openbao_kv.renew_self(bao)
    openbao_kv.revoke_self(bao)

    assert calls == [
        ("POST", "http://bao/v1/auth/token/renew-self", GRANTED),
        ("POST", "http://bao/v1/auth/token/revoke-self", GRANTED),
    ]
