import json
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from scripts.swarm.errors import SwarmError

from scripts import seat_priority
from scripts.inbox.store import InboxStore
from scripts.swarm import effort_range, expert_launch, expert_lineage, expert_seat
from scripts.swarm.store import RedisStore
from tests.swarm.expert_fixture import EXPERT, MASTER, acting, run, seated, started, store
from tests.swarm.test_expert_mission import GOOD

pytestmark = [pytest.mark.unit, pytest.mark.feature("expert-cap-and-effort-by-variable")]
_fixtures = (store,)


@pytest.fixture(autouse=True)
def policy(monkeypatch: pytest.MonkeyPatch) -> None:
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

    def attempt(number: int) -> str:
        try:
            return expert_lineage.start(store, "sw", GOOD, "", "high", MASTER, number).id
        except SwarmError:
            return "refused"

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(pool.map(attempt, (2, 3)))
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
def test_waiting_expert_holds_no_worker_room() -> None:
    waiting = seat_priority.Wait(seat_priority.Request("sw/expert-1", "expert"), 1, "no account")
    room = seat_priority.Room("hive:one", 1, 0, waits=(waiting,))
    assert seat_priority.decide(seat_priority.Request("sw/task", "eng"), room).allowed
