"""A refused master login from end to end with a stand in service: the keeper pass sends the made up renewal key through
a stand in Claude Code, the service refuses it, the stored record takes the mark, the next login answers over the same
service, and the seats of the refused slot start on it."""

import json
import os
import shutil
import sys
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from threading import Thread
from typing import Any
from unittest.mock import patch

import pytest

from scripts import master_claude_login as login
from scripts import openbao_kv
from scripts.feature_checks import refused_login_seats as play
from scripts.hive import login_screens, master_login_recovery, refused_logins
from scripts.routing import claude_ai, native_login
from tests.joined_server import JoinedServer

DATA = "/v1/secret/data/"
OUTSIDE = (
    (openbao_kv, "from_env", openbao_kv.from_env),
    (openbao_kv, "read", openbao_kv.read),
    (openbao_kv, "update", openbao_kv.update),
    (native_login, "answered", native_login.answered),
    (native_login, "rejected", native_login.rejected),
    (claude_ai, "session", claude_ai.session),
)
CLAUDE = """#!PYTHON
import json, os, pathlib, time, urllib.error, urllib.request

def ask(path, doc, key=""):
    url = os.environ["PLAY_SERVICE"] + path
    try:
        with urllib.request.urlopen(urllib.request.Request(url, json.dumps(doc).encode(), {"X-Key": key})) as reply:
            return json.load(reply)
    except urllib.error.HTTPError:
        return {}

path = pathlib.Path(os.environ["CLAUDE_SECURESTORAGE_CONFIG_DIR"], ".credentials.json")
grant = json.loads(path.read_text())["claudeAiOauth"]
if grant.get("refreshToken") and grant["expiresAt"] < (time.time() + 300) * 1000:
    grant = ask("/token", {"key": grant["refreshToken"]})
    path.write_text(json.dumps({"claudeAiOauth": grant}))
served = ask("/turn", {}, grant.get("accessToken", ""))
print(json.dumps({"type": "result", "is_error": not served}))
"""


class Service:
    """The token service, which refuses every renewal key, the turns of one good access, and the store of records."""

    def __init__(self, good: str) -> None:
        self.good = good
        self.renewals: list[str] = []
        self.turns: list[str] = []
        self.records: dict[str, tuple[dict[str, str], int]] = {}

    def answer(self, path: str, body: dict[str, Any] | None, key: str) -> tuple[int, dict[str, Any]]:
        if path == "/token":
            self.renewals.append((body or {})["key"])
            return 400, {"error": "invalid_grant"}
        if path == "/turn":
            self.turns.append(key)
            return (200, {"served": True}) if key == self.good else (401, {})
        name = path.removeprefix(DATA)
        found, version = self.records.get(name, ({}, 0))
        if body is None:
            return (200, {"data": {"data": found, "metadata": {"version": version}}}) if version else (404, {})
        if body["options"]["cas"] != version:
            return 400, {"errors": ["check-and-set parameter did not match the current version"]}
        self.records[name] = (body["data"], version + 1)
        return 200, {}


def _handler(service: Service) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def _reply(self, body: dict[str, Any] | None) -> None:
            status, doc = service.answer(self.path, body, self.headers.get("X-Key", ""))
            raw = json.dumps(doc).encode()
            self.send_response(status)
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:
            self._reply(None)

        def do_POST(self) -> None:
            self._reply(json.loads(self.rfile.read(int(self.headers["Content-Length"]))))

        def log_message(self, format: str, *args: Any) -> None:
            return None

    return Handler


@pytest.fixture
def service(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Service]:
    monkeypatch.setattr("hooks.config.AGENTIHOOKS_HOME", tmp_path / "ah")
    monkeypatch.setattr(refused_logins, "_answered", dict[int, float]())
    monkeypatch.setattr(refused_logins, "_tried", dict[int, float]())
    monkeypatch.setattr(master_login_recovery, "_snapshot", (0.0, dict[int, str]()))
    for name in login.POD_ENVS:
        monkeypatch.delenv(name, raising=False)
    binary = tmp_path / "bin" / "claude"
    binary.parent.mkdir()
    binary.write_text(CLAUDE.replace("PYTHON", sys.executable, 1))
    binary.chmod(0o755)
    monkeypatch.setenv("PATH", f"{binary.parent}{os.pathsep}{os.environ['PATH']}")
    assert shutil.which("claude") == str(binary)
    found = Service(f"play-access-{play.GOOD_SLOT}")
    server = JoinedServer(("127.0.0.1", 0), _handler(found))
    thread = Thread(target=server.serve_forever)
    thread.start()
    monkeypatch.setenv("PLAY_SERVICE", f"http://127.0.0.1:{server.server_address[1]}")
    yield found
    server.shutdown()
    thread.join()
    server.server_close()


def _stored(service: Service, now: float) -> str:
    """Put the record of both logins into the store, the one of the refused slot about to end and renewed by this
    machine, whose slot folder holds the same login. Returns the digest of that login."""
    for number, seconds in ((play.GOOD_SLOT, 7200), (play.REFUSED_SLOT, 60)):
        ends = int((now + seconds) * 1000)
        access = {"accessToken": f"play-access-{number}", "refreshTokenExpiresAt": 9_000_000_000_000, "expiresAt": ends}
        whole = {**access, "refreshToken": f"play-renewal-{number}"}
        account = {"emailAddress": f"slot{number}@play.invalid"}
        mine = number == play.REFUSED_SLOT
        renewer = login.machine() if mine else "another-machine"
        record = {"grant": json.dumps(whole), "account": json.dumps(account), "renewer": renewer}
        service.records[login.creds(number)] = (record, 1)
        held = json.dumps({login.GRANT: whole if mine else access})
        (login.home(number) / login.CREDENTIALS).write_text(held)
    return login.digest(login.slot_grant(play.REFUSED_SLOT))


@pytest.mark.feature("master-login-refused-seats-restart")
def test_a_renewal_key_the_service_refuses_moves_master_and_slave_to_the_login_that_answers(service: Service) -> None:
    now = time.time()
    store, runtime, patches = play.world(now)
    environ = {**os.environ, "OPENBAO_URL": os.environ["PLAY_SERVICE"], "OPENBAO_TOKEN": "play-token"}
    with patches:
        for target, name, real in OUTSIDE:
            patches.enter_context(patch.object(target, name, real))
        refused = _stored(service, now)
        before = {agent.lane: agent.name for agent in store.agents(play.SLUG)}

        master_login_recovery.refresh(environ)
        assert service.renewals == [f"play-renewal-{play.REFUSED_SLOT}"]
        assert service.records[login.creds(play.REFUSED_SLOT)][0][login.REFUSED] == refused

        for second in (0, 15, 30):
            master_login_recovery.refresh(environ)
            login_screens.beat(store.redis, runtime, now + second)
        play.tick_pass(store, runtime, now + 45)
        login_screens.beat(store.redis, runtime, now + 60)
        play.tick_pass(store, runtime, now + 90)
        after = {agent.lane: agent.name for agent in store.agents(play.SLUG) if agent.name in runtime.live}

    assert after.keys() == before.keys() and not set(after.values()) & set(before.values())
    assert {runtime.slots[name] for name in after.values()} == {play.GOOD_SLOT}
    handoff = runtime.tasks[after["master"]]["transfer"]["handoff"]
    assert all(f"> {line}" in handoff for line in [*play.SENT.splitlines(), play.UNSENT])
    assert service.renewals == [f"play-renewal-{play.REFUSED_SLOT}"]
    assert service.good in service.turns
