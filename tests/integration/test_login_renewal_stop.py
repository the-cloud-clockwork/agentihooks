"""A real stop of the hive service process while its keeper renews a master login, against a stand in token service that
takes each renewal key once and a stand in login store. Every key is made up."""

import contextlib
import json
import os
import signal
import socket
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Iterator
from http.server import BaseHTTPRequestHandler
from pathlib import Path

import pytest

from scripts import master_claude_login as login
from scripts.hive import daemon
from tests.joined_server import JoinedServer

REPO = Path(__file__).resolve().parents[2]
ACCOUNT = {"emailAddress": "master@example.com"}
SIGN_IN_ENDS = 4_000_000_000_000
LIMIT_S = 60.0

CLAUDE = """#!{python}
import json, os, pathlib, sys, time, urllib.error, urllib.request

if "status" in sys.argv:
    print("Login method: Claude account")
    raise SystemExit
folder = pathlib.Path(os.environ["CLAUDE_SECURESTORAGE_CONFIG_DIR"])
path, lock = folder / ".credentials.json", folder / ".oauth_refresh.lock"
grant = json.loads(path.read_text())["claudeAiOauth"]
if grant["expiresAt"] / 1000 - time.time() < 300:
    lock.mkdir(exist_ok=True)
    try:
        with urllib.request.urlopen("{url}/token", grant["refreshToken"].encode()) as answer:
            grant |= json.load(answer)
    except urllib.error.HTTPError:
        grant |= {{"accessToken": "", "refreshToken": "", "expiresAt": 0}}
    path.write_text(json.dumps({{"claudeAiOauth": grant}}))
    lock.rmdir()
print(json.dumps({{"type": "result", "is_error": not grant["accessToken"]}}))
"""

SERVICE = """
import os, time
from contextlib import nullcontext
from unittest.mock import patch

from scripts import local_secret, mcp_daemon, serena_router_daemon
from scripts.hive import cli, daemon, lanes, master_login_recovery
from scripts.hive.process_table import TABLE


def keep(connect):
    worker, begun = None, -master_login_recovery.RETRY_SECONDS
    while True:
        worker, begun = master_login_recovery.start(os.environ, worker, begun)
        time.sleep(0.05)


nothing = lambda *given: None
with (
    patch.object(daemon, "fill_operator_env", nothing),
    patch.object(cli, "_refresh_root_bus", nothing),
    patch.object(serena_router_daemon, "ensure", nothing),
    patch.object(mcp_daemon, "ensure", nothing),
    patch.object(local_secret, "refusal", lambda: ""),
    patch.object(type(TABLE), "serve", lambda table: nullcontext()),
    patch.object(lanes, "serve", nothing),
    patch.object(daemon, "run", keep),
):
    cli._daemon("run")
"""


class Services:
    """The token service, which takes only its newest key and only once, and the store of the login records."""

    def __init__(self, key: str) -> None:
        self.valid, self.made = key, 0
        self.sent: list[str] = []
        self.records: dict[str, tuple[dict[str, str], int]] = {}
        self.asked = threading.Event()
        services = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: object) -> None:
                pass

            def _say(self, code: int, doc: dict[str, object]) -> None:
                body = json.dumps(doc).encode()
                with contextlib.suppress(BrokenPipeError, ConnectionResetError):
                    self.send_response(code)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)

            def do_GET(self) -> None:
                found, version = services.records.get(self.path, ({}, 0))
                self._say(200 if version else 404, {"data": {"data": found, "metadata": {"version": version}}})

            def do_POST(self) -> None:
                body = self.rfile.read(int(self.headers["Content-Length"]))
                if self.path == "/token":
                    self._say(*services.renew(body.decode()))
                    return
                version = services.records.get(self.path, ({}, 0))[1]
                services.records[self.path] = (json.loads(body)["data"], version + 1)
                self._say(200, {"data": {"version": version + 1}})

        self.server = JoinedServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def renew(self, key: str) -> tuple[int, dict[str, object]]:
        self.sent.append(key)
        if key != self.valid:
            self.valid = ""
            return 400, {"error": "invalid_grant"}
        self.made += 1
        self.valid = f"made-up-renewal-{self.made}"
        given = {"accessToken": f"made-up-access-{self.made}", "refreshToken": self.valid}
        self.asked.set()
        time.sleep(1.0)
        return 200, {**given, "expiresAt": int((time.time() + 28_800) * 1000)}

    def stored(self) -> dict[str, object]:
        return json.loads(self.records[f"/v1/secret/data/{login.CREDS}"][0]["grant"])


def _until(met: Callable[[], bool], seconds: float = LIMIT_S) -> None:
    ends = time.monotonic() + seconds
    while not met():
        assert time.monotonic() < ends
        time.sleep(0.02)


@pytest.fixture
def services() -> Iterator[Services]:
    found = Services("made-up-renewal-0")
    threading.Thread(target=found.server.serve_forever, daemon=True).start()
    yield found
    found.server.shutdown()
    found.server.server_close()


@pytest.fixture
def service(tmp_path: Path, services: Services) -> Iterator[Callable[[], subprocess.Popen[bytes]]]:
    """Start the hive service over one slot whose login ends in four minutes, so its first pass renews it."""
    slot, programs = tmp_path / "ah" / "master-login" / "claude", tmp_path / "bin"
    slot.mkdir(parents=True)
    programs.mkdir()
    grant = {
        "accessToken": "made-up-access-0",
        "refreshToken": services.valid,
        "expiresAt": int((time.time() + 240) * 1000),
        "refreshTokenExpiresAt": SIGN_IN_ENDS,
    }
    (slot / login.CREDENTIALS).write_text(json.dumps({login.GRANT: grant}))
    (slot / login.CONFIG).write_text(json.dumps({login.ACCOUNT: ACCOUNT}))
    record = {"grant": json.dumps(grant), "account": json.dumps(ACCOUNT), "renewer": socket.gethostname()}
    services.records[f"/v1/secret/data/{login.CREDS}"] = (record, 1)
    claude = programs / "claude"
    claude.write_text(CLAUDE.format(python=sys.executable, url=services.url))
    claude.chmod(0o700)
    environ = {name: value for name, value in os.environ.items() if name not in login.POD_ENVS} | {
        "HOME": str(tmp_path),
        "AGENTIHOOKS_HOME": str(tmp_path / "ah"),
        "OPENBAO_URL": services.url,
        "OPENBAO_TOKEN": "made-up",
        "PATH": f"{programs}{os.pathsep}{os.environ['PATH']}",
        "PYTHONPATH": str(REPO),
    }
    started: list[subprocess.Popen[bytes]] = []

    def start() -> subprocess.Popen[bytes]:
        started.append(subprocess.Popen([sys.executable, "-c", SERVICE], env=environ, start_new_session=True))
        return started[-1]

    yield start
    for process in started:
        _kill(process)


def _kill(process: subprocess.Popen[bytes]) -> None:
    with contextlib.suppress(ProcessLookupError):
        os.killpg(process.pid, signal.SIGKILL)
    process.wait(LIMIT_S)


def _stop_as_its_unit_says(process: subprocess.Popen[bytes]) -> None:
    unit = daemon.unit("/bin/agentihooks")
    if any(f"KillMode={mode}\n" in unit for mode in ("mixed", "process")):
        process.send_signal(signal.SIGTERM)
    else:
        os.killpg(process.pid, signal.SIGTERM)
    process.wait(LIMIT_S)
    if "KillMode=process\n" not in unit:
        _kill(process)


def _held(tmp_path: Path) -> dict[str, object]:
    return json.loads((tmp_path / "ah" / "master-login" / "claude" / login.CREDENTIALS).read_text())[login.GRANT]


@pytest.mark.feature("login-renewal-outlives-stop")
def test_a_stop_of_the_hive_service_in_the_middle_of_a_renewal_keeps_the_login(
    tmp_path: Path, services: Services, service: Callable[[], subprocess.Popen[bytes]]
) -> None:
    running = service()
    assert services.asked.wait(LIMIT_S)
    _stop_as_its_unit_says(running)
    assert services.sent == ["made-up-renewal-0"]
    assert services.stored()["refreshToken"] == services.valid == "made-up-renewal-1"
    assert _held(tmp_path) == {key: value for key, value in services.stored().items() if key != login.RENEWAL}


@pytest.mark.feature("login-renewal-outlives-stop")
def test_a_renewal_that_is_killed_loses_the_login_and_its_key_is_sent_once_more_only(
    tmp_path: Path, services: Services, service: Callable[[], subprocess.Popen[bytes]]
) -> None:
    running = service()
    assert services.asked.wait(LIMIT_S)
    _kill(running)
    os.utime(tmp_path / "ah" / "master-login" / login.RENEWING / login.REFRESH_LOCK, (0, 0))
    name = f"/v1/secret/data/{login.CREDS}"
    record, version = services.records[name]
    services.records[name] = ({**record, login.ASKED: ""}, version + 1)
    service()
    _until(lambda: bool(services.records[name][0].get(login.REFUSED)))
    _until(lambda: _held(tmp_path).get("accessToken") == "made-up-access-0")
    assert services.sent == ["made-up-renewal-0"] * 2
    assert login.RENEWAL not in _held(tmp_path)


@pytest.mark.feature("hive-agents-outlive-service")
def test_hive_unit_stop_keeps_agent_server_and_ends_daemon_helpers(tmp_path: Path) -> None:
    agent_code = (
        "from pathlib import Path; import sys, time; marker=Path(sys.argv[1])\n"
        "while True:\n marker.write_text(str(time.monotonic_ns())); time.sleep(0.02)\n"
    )
    program = f"""
import subprocess, sys, threading, time
from pathlib import Path
from unittest.mock import patch
from scripts.hive import daemon, master_login_recovery
root = Path(sys.argv[1])
subprocess.Popen([sys.executable, "-c", {agent_code!r}, str(root / "agent")])
def pulse(*_given: object) -> None:
    marker = root / f"helper-{{threading.get_ident()}}"
    while True:
        marker.write_text(str(time.monotonic_ns()))
        time.sleep(0.02)
with patch.object(daemon, "publish_headroom", pulse), patch.object(daemon, "publish_herdr_stats", lambda *given: pulse(*given)):
    daemon._keep_helpers({{}}, (None, None, None, None))
    master_login_recovery.outlive_stop()
    while True:
        time.sleep(0.02)
"""
    running = subprocess.Popen([sys.executable, "-c", program, str(tmp_path)], cwd=REPO, start_new_session=True)
    try:
        agent = tmp_path / "agent"
        _until(lambda: agent.exists() and len(list(tmp_path.glob("helper-*"))) == 2, 10)
        _stop_as_its_unit_says(running)
        last_agent = agent.read_bytes()
        helpers = {path: path.read_bytes() for path in tmp_path.glob("helper-*")}
        _until(lambda: agent.read_bytes() != last_agent, 10)
        assert running.poll() is not None
        assert all(path.read_bytes() == kept for path, kept in helpers.items())
    finally:
        _kill(running)
