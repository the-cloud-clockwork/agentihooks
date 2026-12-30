import importlib.util
import inspect
import io
import socket
import stat
import sys
import tempfile
from pathlib import Path

import pytest

from scripts.swarm_v2 import broadcast_bridge, worker_home
from tests.sv2_ldg02_cases import World

pytestmark = pytest.mark.unit

REMOTE = "eng-2@fixture"
UNSERVED = "http://127.0.0.1:9"


@pytest.fixture
def world(monkeypatch):
    found = World(monkeypatch)
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        monkeypatch.setenv("AGENTIHOOKS_SWARM_REDIS_URL", f"redis://127.0.0.1:{probe.getsockname()[1]}/0")
    return found


def grant(monkeypatch, attempt, text):
    monkeypatch.setattr(sys, "stdin", io.StringIO(text))
    return worker_home.main(["grant", str(attempt)])


def launch(world, tmp_path, seat, monkeypatch, url=UNSERVED):
    agent, token = world.start(seat, "task-1")
    assert world.register(agent, token)[0] == 200
    attempt = tmp_path / "attempt"
    (attempt / "run").mkdir(parents=True, exist_ok=True)
    assert grant(monkeypatch, attempt, token + "\n") == 0
    path = str(broadcast_bridge.grant_path(attempt))
    return agent, token, {broadcast_bridge.GRANT_FILE: path, broadcast_bridge.API_URL: url}


def test_a_worker_launch_writes_its_grant_where_only_the_worker_reads_it(world, tmp_path, monkeypatch):
    _, token, environ = launch(world, tmp_path, REMOTE, monkeypatch)
    path = broadcast_bridge.grant_path(tmp_path / "attempt")
    assert path == tmp_path / "attempt" / "run" / "launch-grant"
    assert path.read_text(encoding="utf-8") == token
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert Path(environ[broadcast_bridge.GRANT_FILE]).read_text(encoding="utf-8") == token
    assert sorted(p.name for p in path.parent.iterdir()) == ["launch-grant"]


def test_a_rewritten_grant_replaces_the_previous_one(tmp_path):
    path = tmp_path / "launch-grant"
    broadcast_bridge.store_grant(path, "v2.first.grant")
    broadcast_bridge.store_grant(path, "v2.second.grant\n")
    assert path.read_text(encoding="utf-8") == "v2.second.grant"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


@pytest.mark.feature("emit-through-inbox")
def test_the_claim_path_of_the_swarm_interface_is_an_unknown_path(world):
    from scripts.swarm_v2.api import server

    agent, token = world.start(REMOTE, "task-1")
    assert world.register(agent, token)[0] == 200
    assert "broadcasts" not in inspect.signature(server.Routes).parameters
    routes = server.Routes(world.api, None)
    unknown = routes.route("POST", "/v2/nothing-here", f"Bearer {token}", {})
    assert unknown[0] == 404
    assert routes.route("POST", "/v2/broadcasts/claim", f"Bearer {token}", {"channels": []}) == unknown


@pytest.mark.feature("emit-through-inbox")
@pytest.mark.parametrize("module", ["scripts.swarm_v2.broadcasts", "scripts.swarm_v2.api.broadcasts"])
def test_no_module_keeps_or_serves_a_fleet_broadcast(module):
    assert importlib.util.find_spec(module) is None


def test_the_grant_is_staged_beside_its_file_and_never_in_the_shared_temporary_folder(tmp_path, monkeypatch):
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path / "absent"))
    path = tmp_path / "run" / "launch-grant"
    path.parent.mkdir()
    broadcast_bridge.store_grant(path, "v2.staged.grant")
    assert path.read_bytes() == b"v2.staged.grant"
    assert [p.name for p in path.parent.iterdir()] == ["launch-grant"]


def test_a_grant_file_left_open_to_others_is_replaced_privately(tmp_path):
    path = tmp_path / "launch-grant"
    path.write_text("old")
    path.chmod(0o644)
    broadcast_bridge.store_grant(path, "v2.new.grant")
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert path.read_text(encoding="utf-8") == "v2.new.grant"


def test_the_grant_command_refuses_an_empty_grant(tmp_path, capsys, monkeypatch):
    (tmp_path / "run").mkdir()
    assert grant(monkeypatch, tmp_path, " \n") == 1
    assert capsys.readouterr().err == "ERROR: no launch grant on standard input\n"
    assert not broadcast_bridge.grant_path(tmp_path).exists()
