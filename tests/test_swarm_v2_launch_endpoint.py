import json

import pytest

from scripts.swarm_v2 import broadcast_bridge, worker_home
from tests.test_swarm_v2_launch import API, FIRST, World
from tests.test_worker_home import fixture, inprocess, request  # noqa: F401

pytestmark = pytest.mark.unit


def test_a_home_bootstrapped_from_a_distributed_launch_names_its_swarm_api_and_keeps_its_grant(fixture, monkeypatch):  # noqa: F811
    templates, volume = fixture
    world = World(monkeypatch)
    launch = world.launch(FIRST)
    [spawned] = world.runtime.requests
    worker_home.bootstrap(request(templates, volume, endpoints=spawned.task["endpoints"]))
    attempt = volume / "attempt-1"
    settings = json.loads((attempt / "homes/claude/.claude/settings.json").read_text())
    wrapper = (attempt / "homes/codex/.codex/agentihooks-hook.sh").read_text()
    assert settings["env"]["AGENTIHOOKS_SWARM_API_URL"] == API
    assert f'export AGENTIHOOKS_SWARM_API_URL="${{AGENTIHOOKS_SWARM_API_URL:={API}}}"' in wrapper
    worker_home.store_grant(attempt, launch.grant)
    assert broadcast_bridge.grant_path(attempt).read_text(encoding="utf-8") == launch.grant
