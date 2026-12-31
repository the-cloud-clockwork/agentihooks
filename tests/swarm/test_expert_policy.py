import json
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Lock, get_ident
from types import SimpleNamespace

import pytest

from scripts import seat_priority
from scripts.inbox.store import InboxStore
from scripts.swarm import effort_range, expert_launch, expert_lineage, expert_seat
from scripts.swarm.store import RedisStore, SwarmError
from tests.swarm.expert_fixture import EXPERT, MASTER, acting, run, seated, started, store
from tests.swarm.test_expert_mission import GOOD

pytestmark = [pytest.mark.unit, pytest.mark.feature("expert-cap-and-effort-by-variable")]
_fixtures = (store,)


@pytest.fixture(autouse=True)
def policy(store: RedisStore, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("AGENTIHOOKS_EXPERT_AGENT_CAP", raising=False)
    monkeypatch.delenv("AGENTIHOOKS_EXPERT_EFFORT_MAX", raising=False)


@pytest.mark.parametrize("saved", ["xhigh", "max", "high"])
@pytest.mark.feature("expert-cap-and-effort-by-variable")
def test_stored_effort_is_clamped_across_read_launch_resume_and_child(store: RedisStore, saved: str) -> None:
    lineage = started(store, effort="high")
    key = store.key("sw", expert_lineage.LINEAGES)
    raw = json.loads(store.redis.hget(key, lineage.id))
    raw["effort"] = saved
    store.redis.hset(key, lineage.id, json.dumps(raw))
    assert expert_lineage.get(store, "sw", lineage.id).effort == "high"
    seated(store, EXPERT, lineage.id)
    agent = next(agent for agent in store.agents("sw") if agent.name == EXPERT)
    assert expert_lineage.resumed(store, "sw", agent).effort == "high"
    assert expert_launch.held(saved) == "high"
    assert effort_range.child(SimpleNamespace(), "expert", ["--effort", saved]) == ("high", "high")


@pytest.mark.parametrize("limit", ["medium", "high", "xhigh"])
@pytest.mark.feature("expert-cap-and-effort-by-variable")
def test_environment_limit_is_the_default_and_allows_its_own_effort(
    monkeypatch: pytest.MonkeyPatch, limit: str
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_EXPERT_EFFORT_MAX", limit)
    assert expert_launch.held(None) == limit
    assert expert_launch.held("xhigh") == limit
    assert effort_range.bounds(SimpleNamespace(), "expert") == (limit, limit)


@pytest.mark.parametrize("invalid", ["max", "unknown"])
@pytest.mark.feature("expert-cap-and-effort-by-variable")
def test_invalid_effort_limit_names_the_refusal_and_uses_high(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], invalid: str
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_EXPERT_EFFORT_MAX", invalid)
    assert expert_launch.held(None) == "high"
    refused = capsys.readouterr().err
    assert "AGENTIHOOKS_EXPERT_EFFORT_MAX" in refused and invalid in refused and "high" in refused


@pytest.mark.feature("expert-cap-and-effort-by-variable")
def test_third_start_names_both_places_and_writes_nothing(store: RedisStore) -> None:
    first, second = started(store, effort="high"), started(store, effort="high")
    seated(store, EXPERT, first.id)
    with pytest.raises(SwarmError) as refused:
        started(store, effort="high")
    assert "2" in str(refused.value) and first.id in str(refused.value) and second.id in str(refused.value)
    assert len(expert_lineage.running(store, "sw")) == 2
    assert store.redis.get(store.key("sw", expert_lineage.SEQUENCE)) == "2"


@pytest.mark.feature("expert-cap-and-effort-by-variable")
def test_two_simultaneous_starts_take_only_one_last_place(store: RedisStore) -> None:
    started(store, effort="high")
    together, guard = Barrier(2), Lock()
    joined: set[int] = set()
    sequence = store.key("sw", expert_lineage.SEQUENCE)

    def pause(*command: object) -> None:
        if command[:2] != ("GET", sequence):
            return
        identity = get_ident()
        with guard:
            first = identity not in joined
            joined.add(identity)
        if first:
            together.wait(timeout=10)

    def attempt(number: int) -> str:
        try:
            return expert_lineage.start(store, "sw", GOOD, "", "high", MASTER, number).id
        except SwarmError:
            return "refused"

    store.redis.server.on_command = pause
    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            results = list(pool.map(attempt, (2, 3)))
    finally:
        store.redis.server.on_command = None
    assert len(joined) == 2
    assert results.count("refused") == 1
    assert len(expert_lineage.running(store, "sw")) == 2


@pytest.mark.feature("expert-cap-and-effort-by-variable")
def test_cap_zero_refuses_every_start(store: RedisStore, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENTIHOOKS_EXPERT_AGENT_CAP", "0")
    with pytest.raises(SwarmError, match="0"):
        started(store, effort="high")
    assert expert_lineage.running(store, "sw") == []


@pytest.mark.feature("expert-cap-and-effort-by-variable")
def test_proof_completion_frees_a_place_and_never_awaits_another_mission(store: RedisStore) -> None:
    first = started(store, effort="high")
    started(store, effort="high")
    expert_lineage.complete(store, "sw", first.id, EXPERT, "accepted mission proof", 2_000)
    assert started(store, effort="high").id == "expert-3"
    assert not expert_lineage.runs(store, "sw", first.id)


@pytest.mark.feature("expert-cap-and-effort-by-variable")
def test_expert_cannot_go_on_ends_lineage_reports_to_master_and_frees_place(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    first = started(store, effort="high")
    seated(store, EXPERT, first.id)
    started(store, effort="high")
    acting(monkeypatch, EXPERT)
    assert run("sw", "expert", "cannot", "--note", "cannot continue because the required evidence is gone") == 0
    ended = expert_lineage.get(store, "sw", first.id)
    assert ended.state == expert_lineage.STOPPED
    assert "required evidence is gone" in ended.note
    assert any("required evidence is gone" in item.text for item in InboxStore(store.redis).open_items("master@sw"))
    assert next(agent for agent in store.agents("sw") if agent.name == EXPERT).state == "finished"
    assert started(store, effort="high").id == "expert-3"


@pytest.mark.feature("expert-cap-and-effort-by-variable")
def test_seats_launch_oldest_only_when_existing_lineages_exceed_new_cap(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_EXPERT_AGENT_CAP", "3")
    rows = [started(store, effort="high", at=at) for at in (3, 1, 2)]
    monkeypatch.setenv("AGENTIHOOKS_EXPERT_AGENT_CAP", "2")
    launched: list[str] = []
    monkeypatch.setattr(expert_seat, "_launch", lambda *args: launched.append(args[-2].id) or [])
    expert_seat._serve("sw", store.config("sw"), store, SimpleNamespace(), 10)
    assert launched == [rows[1].id, rows[2].id]


@pytest.mark.feature("expert-cap-and-effort-by-variable")
@pytest.mark.parametrize("resource", ["hive:one", "slots:one", "swarm:sw", "account:claude:probe"])
def test_waiting_expert_holds_no_worker_room(resource: str) -> None:
    waiting = seat_priority.Wait(seat_priority.Request("sw/expert-1", "expert"), 1, "no account")
    room = seat_priority.Room(resource, 1, 0, waits=(waiting,))
    assert seat_priority.decide(seat_priority.Request("sw/task", "eng"), room).allowed


@pytest.mark.feature("expert-cap-and-effort-by-variable")
@pytest.mark.parametrize("value", ["-1", "two", "1.5", ""])
def test_invalid_cap_reports_why_and_uses_two(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], value: str
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_EXPERT_AGENT_CAP", value)
    assert expert_launch.policy().cap == 2
    assert "whole number from 0" in capsys.readouterr().err


@pytest.mark.feature("expert-cap-and-effort-by-variable")
def test_status_names_effective_values_places_and_sources(
    store: RedisStore, capsys: pytest.CaptureFixture[str]
) -> None:
    started(store, effort="high")
    assert run("sw", "expert", "status") == 0
    shown = capsys.readouterr().out
    assert "expert cap 2 (default)" in shown
    assert "places taken 1" in shown
    assert "effort limit high (default)" in shown


@pytest.mark.feature("expert-cap-and-effort-by-variable")
def test_empty_json_status_still_exposes_policy_and_zero_occupancy(
    store: RedisStore, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run("sw", "expert", "status", "--json") == 0
    assert json.loads(capsys.readouterr().out) == {
        "policy": {
            "cap": 2,
            "effort_max": "high",
            "cap_source": "default",
            "effort_source": "default",
            "places_taken": 0,
        },
        "lineages": [],
    }


@pytest.mark.feature("expert-cap-and-effort-by-variable")
def test_live_check_reads_cap_and_effort_and_rejects_excess(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.feature_checks import expert_policy

    first = started(store, effort="high")
    seated(store, EXPERT, first.id)
    agent = next(agent for agent in store.agents("sw") if agent.name == EXPERT)
    store.put_agent("sw", expert_lineage.replace(agent, harness="claude", model="fable", effort="high"))
    assert expert_policy.main(store) == 0
    rows = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    assert next(row for row in rows if row["swarm"] == "sw")["places_taken"] == 1
    monkeypatch.setenv("AGENTIHOOKS_EXPERT_AGENT_CAP", "0")
    assert expert_policy.main(store) == 1
    monkeypatch.setenv("AGENTIHOOKS_EXPERT_AGENT_CAP", "2")
    store.put_agent("sw", expert_lineage.replace(agent, harness="claude", model="fable", effort="xhigh"))
    assert expert_policy.main(store) == 1


@pytest.mark.feature("expert-cap-and-effort-by-variable")
def test_a_worker_cannot_end_an_expert_with_an_inability_report(
    store: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    from tests.swarm.expert_fixture import ENGINEER

    first = started(store, effort="high")
    acting(monkeypatch, ENGINEER)
    assert run("sw", "expert", "cannot", "--note", "cannot go on") == 1
    assert expert_lineage.runs(store, "sw", first.id)


@pytest.mark.feature("expert-cap-and-effort-by-variable")
@pytest.mark.parametrize("ceiling", ["medium", "high", "xhigh"])
def test_direct_harness_boundaries_obey_the_supplied_environment(ceiling: str) -> None:
    from scripts import init_agent

    environ = {
        expert_launch.EFFORT_VARIABLE: ceiling,
        effort_range.LANE_ENV: "expert",
        effort_range.VARIABLE: "xhigh:xhigh",
    }
    assert init_agent.model_effort("claude", ["--effort", "xhigh"], environ)[1] == ceiling
    assert effort_range.launch_args("claude", ["--effort", "xhigh"], environ)[-1] == ceiling


@pytest.mark.feature("expert-cap-and-effort-by-variable")
def test_terminal_server_keeps_both_policy_variables_and_drops_agent_identity() -> None:
    from scripts import herdr_host

    kept = herdr_host.server_environ(
        {
            expert_launch.CAP_VARIABLE: "2",
            expert_launch.EFFORT_VARIABLE: "high",
            "AGENTIHOOKS_AGENT_NAME": EXPERT,
        }
    )
    assert kept[expert_launch.CAP_VARIABLE] == "2"
    assert kept[expert_launch.EFFORT_VARIABLE] == "high"
    assert "AGENTIHOOKS_AGENT_NAME" not in kept


@pytest.mark.feature("expert-cap-and-effort-by-variable")
def test_only_an_expert_can_report_inability_at_the_context_limit() -> None:
    from hooks.context.context_recycle import _swarm_step

    command = ["sw", "expert", "cannot", "--note", "required evidence is gone"]
    assert _swarm_step(command, "sw", True)
    assert not _swarm_step(command, "sw", False)
    assert not _swarm_step([*command[:-1], ""], "sw", True)
