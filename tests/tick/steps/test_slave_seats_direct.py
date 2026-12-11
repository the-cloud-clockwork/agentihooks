from types import SimpleNamespace
from typing import Any

import pytest

from scripts.swarm import reaper, tick
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
from scripts.swarm_v2 import slave_seats
from scripts.tick.steps import masters

pytestmark = pytest.mark.unit

SLUG = "sw"
FRONT = f"master@{SLUG}"
SLAVE_FRONT = f"slave@{SLUG}"


@pytest.fixture
def server():
    import fakeredis

    return fakeredis.FakeServer()


@pytest.fixture
def swarm(server) -> RedisStore:
    import fakeredis

    store = RedisStore(fakeredis.FakeRedis(server=server, decode_responses=True))
    store.create(SwarmConfig(SLUG, "/repo", max_eng=1, max_ci=1))
    return store


class _NeverRetires:
    def live_names(self) -> set[str]:
        return set()

    def retire(self, agent: AgentRecord, homes: list[Any]) -> bool:
        raise AssertionError("retire must not be called for a slave not held live")


def test_slave_seats_calls_slave_seats_run_with_the_pass_state(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[Any, ...]] = []

    def fake_run(slug: str, config: Any, store: Any, runtime: Any, doc: dict, now_ms: int) -> list[str]:
        calls.append((slug, config, store, runtime, doc, now_ms))
        return ["placed slave x"]

    monkeypatch.setattr("scripts.swarm_v2.slave_seats.run", fake_run)
    state = {
        "slug": "sw",
        "config": SimpleNamespace(state="running"),
        "store": SimpleNamespace(),
        "runtime": SimpleNamespace(),
        "doc": {"tasks": []},
        "now_ms": 999,
    }
    result = masters._slave_seats(tick, state.__getitem__)
    assert result == ["placed slave x"]
    assert calls == [(state["slug"], state["config"], state["store"], state["runtime"], state["doc"], state["now_ms"])]


def test_slave_seats_returns_the_skip_message_when_the_ledger_refuses(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_run(slug: str, config: Any, store: Any, runtime: Any, doc: dict, now_ms: int) -> list[str]:
        raise tick.LedgerRefused("locked")

    monkeypatch.setattr("scripts.swarm_v2.slave_seats.run", fake_run)
    state = {
        "slug": "sw",
        "config": SimpleNamespace(state="running"),
        "store": SimpleNamespace(),
        "runtime": SimpleNamespace(),
        "doc": {},
        "now_ms": 1,
    }
    result = masters._slave_seats(tick, state.__getitem__)
    assert len(result) == 1
    assert "the ledger refused its write" in result[0]


def test_paired_keeps_only_the_text_before_the_first_at_sign(swarm: RedisStore) -> None:
    swarm.put_agent(SLUG, AgentRecord("sw-master-9", "master", "master", harness="claude", model="opus", effort="high"))
    paired = slave_seats._paired(swarm, SLUG, {f"master@second@{SLUG}": "sw-master-9"})
    assert set(paired) == {"master"}


def test_retire_orphans_live_bares_use_the_first_at_sign_only(swarm: RedisStore) -> None:
    swarm.put_agent(SLUG, AgentRecord("sw-slave-1", "slave", "slave", seat=SLAVE_FRONT, state="working"))
    actions = slave_seats._retire_orphans(SLUG, swarm, _NeverRetires(), {f"master@second@{SLUG}": "sw-master-9"}, set())
    assert actions == []
    assert "sw-slave-1" in {a.name for a in swarm.agents(SLUG)}


def test_retire_orphans_continues_past_a_skipped_non_slave_agent_to_retire_the_next(swarm: RedisStore) -> None:
    swarm.put_agent(SLUG, AgentRecord("sw-aaa-eng", "eng", "eng", seat=f"eng@{SLUG}", state="working"))
    swarm.put_agent(SLUG, AgentRecord("sw-zzz-slave", "slave", "slave", seat=f"slave-9@{SLUG}", state="working"))
    actions = slave_seats._retire_orphans(SLUG, swarm, _NeverRetires(), {}, set())
    assert actions == [slave_seats.RETIRED.format(name="sw-zzz-slave", seat=f"slave-9@{SLUG}")]
    assert "sw-zzz-slave" not in {a.name for a in swarm.agents(SLUG)}


def test_retire_orphans_bare_seat_uses_the_first_at_sign_only(swarm: RedisStore) -> None:
    seat = f"slave@second@{SLUG}"
    swarm.put_agent(SLUG, AgentRecord("sw-slave-1", "slave", "slave", seat=seat, state="working"))
    actions = slave_seats._retire_orphans(SLUG, swarm, _NeverRetires(), {}, set())
    assert actions == [slave_seats.RETIRED.format(name="sw-slave-1", seat=seat)]
    assert "sw-slave-1" not in {a.name for a in swarm.agents(SLUG)}


def test_retire_orphans_continues_past_a_slave_tied_to_a_live_master_to_retire_the_next(swarm: RedisStore) -> None:
    swarm.put_agent(SLUG, AgentRecord("sw-aaa-slave", "slave", "slave", seat=SLAVE_FRONT, state="working"))
    swarm.put_agent(SLUG, AgentRecord("sw-zzz-slave", "slave", "slave", seat=f"slave-2@{SLUG}", state="working"))
    actions = slave_seats._retire_orphans(SLUG, swarm, _NeverRetires(), {FRONT: "sw-master-1"}, set())
    assert actions == [slave_seats.RETIRED.format(name="sw-zzz-slave", seat=f"slave-2@{SLUG}")]
    assert "sw-aaa-slave" in {a.name for a in swarm.agents(SLUG)}


def test_retire_orphans_passes_the_live_agent_and_its_scratch_homes_to_retire(swarm: RedisStore) -> None:
    swarm.put_agent(SLUG, AgentRecord("sw-slave-1", "slave", "slave", seat=SLAVE_FRONT, state="working"))
    calls: list[tuple[AgentRecord, list[Any]]] = []

    class _Runtime:
        def live_names(self) -> set[str]:
            return {"sw-slave-1"}

        def retire(self, agent: AgentRecord, homes: list[Any]) -> bool:
            calls.append((agent, homes))
            return True

    slave_seats._retire_orphans(SLUG, swarm, _Runtime(), {}, {"sw-slave-1"})
    assert len(calls) == 1
    called_agent, called_homes = calls[0]
    assert called_agent.name == "sw-slave-1"
    assert called_homes == reaper.scratch_homes(SLUG, called_agent.task)


def test_retire_orphans_continues_past_a_stuck_slave_to_retire_the_next(swarm: RedisStore) -> None:
    swarm.put_agent(SLUG, AgentRecord("sw-aaa-slave", "slave", "slave", seat=SLAVE_FRONT, state="working"))
    swarm.put_agent(SLUG, AgentRecord("sw-zzz-slave", "slave", "slave", seat=f"slave-2@{SLUG}", state="working"))

    class _Runtime:
        def live_names(self) -> set[str]:
            return {"sw-aaa-slave"}

        def retire(self, agent: AgentRecord, homes: list[Any]) -> bool:
            return False

    actions = slave_seats._retire_orphans(SLUG, swarm, _Runtime(), {}, {"sw-aaa-slave"})
    assert actions == [
        slave_seats.STUCK.format(name="sw-aaa-slave"),
        slave_seats.RETIRED.format(name="sw-zzz-slave", seat=f"slave-2@{SLUG}"),
    ]
    assert "sw-aaa-slave" in {a.name for a in swarm.agents(SLUG)}
    assert "sw-zzz-slave" not in {a.name for a in swarm.agents(SLUG)}


def test_retire_orphans_redirects_to_the_slaves_own_master(swarm: RedisStore, monkeypatch: pytest.MonkeyPatch) -> None:
    swarm.put_agent(SLUG, AgentRecord("sw-slave-1", "slave", "slave", seat=SLAVE_FRONT, state="working"))
    calls: list[tuple[Any, ...]] = []
    monkeypatch.setattr(
        slave_seats, "_redirect_to_master", lambda store, slug, seat, master: calls.append((store, slug, seat, master))
    )
    slave_seats._retire_orphans(SLUG, swarm, _NeverRetires(), {}, set())
    assert calls == [(swarm, SLUG, SLAVE_FRONT, "master")]


def test_retire_orphans_notifies_the_correct_seat_crons_on_retirement(
    swarm: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.swarm import seat_crons

    swarm.put_agent(SLUG, AgentRecord("sw-slave-1", "slave", "slave", seat=SLAVE_FRONT, state="working"))
    calls: list[tuple[str, str]] = []
    monkeypatch.setattr(seat_crons, "on_slave_retired", lambda slug, seat: calls.append((slug, seat)))
    slave_seats._retire_orphans(SLUG, swarm, _NeverRetires(), {}, set())
    assert calls == [(SLUG, SLAVE_FRONT)]


def _master_agent(name: str, seat: str) -> AgentRecord:
    return AgentRecord(
        name, "master", "master", seat=seat, harness="claude", model="opus", effort="high", state="working"
    )


def test_run_passes_live_names_through_to_retire_orphans_and_taken_slave_seats(
    swarm: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = swarm.config(SLUG)
    live_names = {"only-live"}
    retire_calls: list[tuple[Any, ...]] = []
    taken_calls: list[tuple[Any, ...]] = []

    def fake_retire_orphans(
        slug: str, store: RedisStore, runtime: Any, live_masters: dict[str, str], names: set[str]
    ) -> list[str]:
        retire_calls.append((slug, store, runtime, live_masters, names))
        return []

    def fake_taken(store: RedisStore, slug: str, names: set[str]) -> set[str]:
        taken_calls.append((store, slug, names))
        return set()

    monkeypatch.setattr(slave_seats, "_retire_orphans", fake_retire_orphans)
    monkeypatch.setattr(slave_seats, "_paired", lambda store, slug, live_masters: {})
    monkeypatch.setattr(slave_seats, "taken_slave_seats", fake_taken)
    runtime = SimpleNamespace(live_names=lambda: live_names)

    slave_seats.run(SLUG, config, swarm, runtime, {}, 0)

    assert retire_calls == [(SLUG, swarm, runtime, {}, live_names)]
    assert taken_calls == [(swarm, SLUG, live_names)]


def test_run_sends_the_slave_lane_and_task_dict_to_placed_elsewhere(swarm: RedisStore) -> None:
    swarm.put_agent(SLUG, _master_agent("sw-master-1", FRONT))
    swarm.seats.occupy(FRONT, "sw-master-1", at=1)
    config = swarm.config(SLUG)
    calls: list[tuple[str, dict[str, str]]] = []

    def refusal(lane: str, task: dict[str, str]) -> str:
        calls.append((lane, task))
        return ""

    runtime = SimpleNamespace(
        live_names=lambda: {"sw-master-1"}, placement_refusal=refusal, has_capacity=lambda config: False
    )
    slave_seats.run(SLUG, config, swarm, runtime, {}, 777)

    assert calls == [("slave", {"id": "slave", "seat": SLAVE_FRONT})]


def test_run_continues_past_a_placement_refusal_to_reach_the_next_master(swarm: RedisStore) -> None:
    swarm.put_agent(SLUG, _master_agent("sw-master-1", FRONT))
    swarm.seats.occupy(FRONT, "sw-master-1", at=1)
    swarm.put_agent(SLUG, _master_agent("sw-master-2", f"master-2@{SLUG}"))
    swarm.seats.occupy(f"master-2@{SLUG}", "sw-master-2", at=1)
    config = swarm.config(SLUG)
    seen: list[Any] = []

    def refusal(lane: str, task: dict[str, str]) -> str:
        return "no room for the first slave" if task["seat"] == SLAVE_FRONT else ""

    runtime = SimpleNamespace(
        live_names=lambda: {"sw-master-1", "sw-master-2"},
        placement_refusal=refusal,
        has_capacity=lambda cfg: seen.append(cfg) or False,
    )
    actions = slave_seats.run(SLUG, config, swarm, runtime, {}, 0)
    assert seen == [config]
    assert actions == ["no room for the first slave", "no session slot for the slave, waiting"]


def test_run_sends_the_real_config_to_no_slot_for_every_paired_master(swarm: RedisStore) -> None:
    swarm.put_agent(SLUG, _master_agent("sw-master-1", FRONT))
    swarm.seats.occupy(FRONT, "sw-master-1", at=1)
    swarm.put_agent(SLUG, _master_agent("sw-master-2", f"master-2@{SLUG}"))
    swarm.seats.occupy(f"master-2@{SLUG}", "sw-master-2", at=1)
    config = swarm.config(SLUG)
    seen: list[Any] = []
    runtime = SimpleNamespace(
        live_names=lambda: {"sw-master-1", "sw-master-2"}, has_capacity=lambda cfg: seen.append(cfg) or False
    )
    actions = slave_seats.run(SLUG, config, swarm, runtime, {}, 0)
    assert seen == [config, config]
    assert len(actions) == 2


def test_run_skips_a_taken_slave_seat_and_still_reaches_the_next_master(swarm: RedisStore) -> None:
    swarm.put_agent(SLUG, _master_agent("sw-master-1", FRONT))
    swarm.seats.occupy(FRONT, "sw-master-1", at=1)
    swarm.put_agent(SLUG, AgentRecord("sw-slave-1", "slave", "slave", seat=SLAVE_FRONT, state="working"))
    swarm.put_agent(SLUG, _master_agent("sw-master-2", f"master-2@{SLUG}"))
    swarm.seats.occupy(f"master-2@{SLUG}", "sw-master-2", at=1)
    config = swarm.config(SLUG)
    seen: list[Any] = []
    runtime = SimpleNamespace(
        live_names=lambda: {"sw-master-1", "sw-master-2", "sw-slave-1"},
        has_capacity=lambda cfg: seen.append(cfg) or False,
    )
    actions = slave_seats.run(SLUG, config, swarm, runtime, {}, 0)
    assert seen == [config]
    assert len(actions) == 1


def test_run_passes_the_real_config_store_and_runtime_through_to_place(
    swarm: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    swarm.put_agent(SLUG, _master_agent("sw-master-1", FRONT))
    swarm.seats.occupy(FRONT, "sw-master-1", at=1)
    config = swarm.config(SLUG)
    calls: list[tuple[Any, ...]] = []

    def fake_place(
        slug: str, cfg: SwarmConfig, store: RedisStore, runtime: Any, slave_bare: str, master: AgentRecord, now_ms: int
    ) -> str:
        calls.append((slug, cfg, store, runtime, slave_bare, master, now_ms))
        return "placed!"

    monkeypatch.setattr(slave_seats, "_place", fake_place)
    runtime = SimpleNamespace(live_names=lambda: {"sw-master-1"}, has_capacity=lambda cfg: True)

    slave_seats.run(SLUG, config, swarm, runtime, {}, 777)

    assert len(calls) == 1
    slug_arg, cfg_arg, store_arg, runtime_arg, slave_bare_arg, _master_arg, now_arg = calls[0]
    assert slug_arg == SLUG
    assert cfg_arg is config
    assert store_arg is swarm
    assert runtime_arg is runtime
    assert slave_bare_arg == "slave"
    assert now_arg == 777
