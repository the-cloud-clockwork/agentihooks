import json
from dataclasses import asdict

import pytest

from scripts.swarm import cli, prompt, templates
from scripts.swarm.health.findings import _is_worker
from scripts.swarm.store import RedisStore, SwarmConfig
from scripts.swarm_ledger import api_service, ledger_server, ledger_tasks
from tests.swarm.test_tick import FakeLedger


@pytest.fixture
def store():
    from tests.store_double import StoreDouble

    found = RedisStore(StoreDouble())
    found.create(SwarmConfig("sw", "/repo", 1, 1, state="paused"))
    return found


def test_old_config_defaults_and_zero_cap_round_trips(store):
    store.redis.hdel(store.key("sw", "config"), "max_plan")
    assert store.config("sw").max_plan == 1
    assert store.update("sw", max_plan=0).max_plan == 0
    assert store.config("sw").max_plan == 0


def test_create_set_list_status_and_saved_template_carry_the_cap(store, monkeypatch, capsys):
    ledger = FakeLedger([])
    ledger.said = []
    ledger.say = lambda slug, text, by=None: ledger.said.append(text)
    monkeypatch.setattr(cli, "connect", lambda: store)
    monkeypatch.setattr(cli, "LedgerClient", lambda: ledger)
    assert cli.main(["new", "create", "--repo", "/repo", "--max-plan-agents", "3"]) == 0
    assert store.config("new").max_plan == 3
    assert cli.main(["sw", "set", "max-plan-agents=2"]) == 0
    assert json.loads(capsys.readouterr().out.splitlines()[-1])["max_plan"] == 2
    assert templates.from_config("saved", store.config("sw")).lanes["plan"].cap == 2
    assert cli.main(["list"]) == 0
    assert "plan 2" in capsys.readouterr().out
    assert cli.main(["sw", "status"]) == 0
    assert "plan 2" in capsys.readouterr().out
    assert cli.main(["sw", "status", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["config"]["max_plan"] == 2


def test_ledger_accepts_planner_lane_and_prompt_names_role():
    ledger_tasks.check_task({"id": "slice", "lane": "plan", "kind": "plan"})
    text = prompt.build("sw", "/repo", "plan", "planner@abcdef-0001", {"id": "slice", "title": "Slice"})
    assert "a planner" in text
    assert not _is_worker("planner@abcdef-0001")
    assert _is_worker("engineer@abcdef-0001")
    assert _is_worker("ci@abcdef-0001")


@pytest.mark.parametrize("cap", [0, 2, 50])
def test_page_control_sets_planner_cap(cap):
    assert api_service.control_argv({"action": "set", "max_plan": cap}) == ["set", f"max-plan-agents={cap}"]


@pytest.mark.parametrize("cap", [-1, 51, True, "2"])
def test_page_refuses_invalid_planner_cap(cap):
    with pytest.raises(ValueError, match="max_plan"):
        api_service.control_argv({"action": "set", "max_plan": cap})


def test_templates_keep_planner_profile_and_cap():
    config = SwarmConfig("sw", "/repo", 1, 1)
    template = templates.from_config("saved", config)
    assert asdict(template.lanes["plan"])["profile"] == "planner"
    assert template.lanes["plan"].cap == 1


def test_empty_page_set_names_all_cap_fields():
    with pytest.raises(ValueError) as caught:
        api_service.control_argv({"action": "set"})
    assert (
        str(caught.value)
        == "set needs max_eng, max_ci, max_plan, max_agents, masters_step, compact_limit, effort_min, effort_max, "
        "autonomy, scaling, load_high, load_low, memory_per_agent_mb, claude_model, codex_model, master_agent, "
        "overlays or gates"
    )


def test_page_set_maps_catalog_models_and_refuses_unknown(monkeypatch):
    models = {"claude": [{"model": "sonnet"}], "codex": [{"model": "gpt-6-sol"}]}
    monkeypatch.setattr(ledger_server, "swarm_models", lambda: models)
    assert api_service.control_argv({"action": "set", "claude_model": "sonnet", "codex_model": "gpt-6-sol"}) == [
        "set",
        "claude-model=sonnet",
        "codex-model=gpt-6-sol",
    ]
    for field in ("claude_model", "codex_model"):
        with pytest.raises(ValueError, match="catalog"):
            api_service.control_argv({"action": "set", field: "unknown"})


@pytest.mark.parametrize("limit", [100, 650, 1000])
def test_page_control_sets_the_compact_limit(limit):
    assert api_service.control_argv({"action": "set", "compact_limit": limit}) == ["set", f"compact-limit={limit}"]


@pytest.mark.parametrize("limit", [0, 99, 1001])
def test_page_refuses_a_compact_limit_outside_100_to_1000(limit):
    with pytest.raises(ValueError) as caught:
        api_service.control_argv({"action": "set", "compact_limit": limit})
    assert str(caught.value) == "compact_limit must be a whole number from 100 to 1000"


@pytest.mark.parametrize("mode", ["manual", "assist", "delegate", "full"])
def test_page_control_sets_each_autonomy_mode(mode):
    assert api_service.control_argv({"action": "set", "autonomy": mode}) == ["set", f"autonomy={mode}"]


def test_page_refuses_an_unknown_autonomy_mode():
    with pytest.raises(ValueError) as caught:
        api_service.control_argv({"action": "set", "autonomy": "auto"})
    assert str(caught.value) == "autonomy must be one of manual, assist, delegate, full"


def test_create_parser_defaults_to_template_and_parses_integer_cap():
    parser = cli.build_parser()
    assert parser.parse_args(["sw", "create", "--repo", "/repo"]).max_plan_agents is None
    assert parser.parse_args(["sw", "create", "--repo", "/repo", "--max-plan-agents", "0"]).max_plan_agents == 0
    with pytest.raises(SystemExit):
        parser.parse_args(["sw", "create", "--repo", "/repo", "--max-plan-agents", "invalid"])
