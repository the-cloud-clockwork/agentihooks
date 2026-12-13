from types import SimpleNamespace
from typing import Any

import pytest

from scripts.handoff import transfers
from scripts.swarm import prompt, reaper, seat_crons, seat_spawn, tick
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

    def fake_run(
        slug: str, config: Any, store: Any, runtime: Any, doc: dict, now_ms: int, ledger: Any = None
    ) -> list[str]:
        calls.append((slug, config, store, runtime, doc, now_ms, ledger))
        return ["placed slave x"]

    monkeypatch.setattr("scripts.swarm_v2.slave_seats.run", fake_run)
    state = {
        "slug": "sw",
        "config": SimpleNamespace(state="running"),
        "store": SimpleNamespace(),
        "runtime": SimpleNamespace(),
        "doc": {"tasks": []},
        "now_ms": 999,
        "ledger": SimpleNamespace(),
    }
    result = masters._slave_seats(tick, state.__getitem__)
    assert result == ["placed slave x"]
    assert calls == [
        (
            state["slug"],
            state["config"],
            state["store"],
            state["runtime"],
            state["doc"],
            state["now_ms"],
            state["ledger"],
        )
    ]


def test_slave_seats_returns_the_skip_message_when_the_ledger_refuses(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_run(
        slug: str, config: Any, store: Any, runtime: Any, doc: dict, now_ms: int, ledger: Any = None
    ) -> list[str]:
        raise tick.LedgerRefused("locked")

    monkeypatch.setattr("scripts.swarm_v2.slave_seats.run", fake_run)
    state = {
        "slug": "sw",
        "config": SimpleNamespace(state="running"),
        "store": SimpleNamespace(),
        "runtime": SimpleNamespace(),
        "doc": {},
        "now_ms": 1,
        "ledger": SimpleNamespace(),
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


def _never_asked(config: SwarmConfig) -> bool:
    raise AssertionError("a slave is never refused by the session slot pool")


def _placing(placed: list[tuple[SwarmConfig, str]]) -> Any:
    def place(
        slug: str, cfg: SwarmConfig, store: RedisStore, runtime: Any, slave_bare: str, master: AgentRecord, now_ms: int
    ) -> tuple[str, bool]:
        placed.append((cfg, slave_bare))
        return f"placed {slave_bare}", False

    return place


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


def test_run_continues_past_a_placement_refusal_to_reach_the_next_master(
    swarm: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    swarm.put_agent(SLUG, _master_agent("sw-master-1", FRONT))
    swarm.seats.occupy(FRONT, "sw-master-1", at=1)
    swarm.put_agent(SLUG, _master_agent("sw-master-2", f"master-2@{SLUG}"))
    swarm.seats.occupy(f"master-2@{SLUG}", "sw-master-2", at=1)
    config = swarm.config(SLUG)
    placed: list[tuple[SwarmConfig, str]] = []
    monkeypatch.setattr(slave_seats, "_place", _placing(placed))

    def refusal(lane: str, task: dict[str, str]) -> str:
        return "no room for the first slave" if task["seat"] == SLAVE_FRONT else ""

    runtime = SimpleNamespace(
        live_names=lambda: {"sw-master-1", "sw-master-2"}, placement_refusal=refusal, has_capacity=_never_asked
    )
    actions = slave_seats.run(SLUG, config, swarm, runtime, {}, 0)
    assert placed == [(config, "slave-2")]
    assert actions == ["no room for the first slave", "placed slave-2"]


def test_run_places_every_paired_master_slave_without_asking_the_session_slot_pool(
    swarm: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    swarm.put_agent(SLUG, _master_agent("sw-master-1", FRONT))
    swarm.seats.occupy(FRONT, "sw-master-1", at=1)
    swarm.put_agent(SLUG, _master_agent("sw-master-2", f"master-2@{SLUG}"))
    swarm.seats.occupy(f"master-2@{SLUG}", "sw-master-2", at=1)
    config = swarm.config(SLUG)
    placed: list[tuple[SwarmConfig, str]] = []
    monkeypatch.setattr(slave_seats, "_place", _placing(placed))
    runtime = SimpleNamespace(live_names=lambda: {"sw-master-1", "sw-master-2"}, has_capacity=_never_asked)
    actions = slave_seats.run(SLUG, config, swarm, runtime, {}, 0)
    assert placed == [(config, "slave"), (config, "slave-2")]
    assert actions == ["placed slave", "placed slave-2"]


def test_run_skips_a_taken_slave_seat_and_still_reaches_the_next_master(
    swarm: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    swarm.put_agent(SLUG, _master_agent("sw-master-1", FRONT))
    swarm.seats.occupy(FRONT, "sw-master-1", at=1)
    swarm.put_agent(SLUG, AgentRecord("sw-slave-1", "slave", "slave", seat=SLAVE_FRONT, state="working"))
    swarm.put_agent(SLUG, _master_agent("sw-master-2", f"master-2@{SLUG}"))
    swarm.seats.occupy(f"master-2@{SLUG}", "sw-master-2", at=1)
    config = swarm.config(SLUG)
    placed: list[tuple[SwarmConfig, str]] = []
    monkeypatch.setattr(slave_seats, "_place", _placing(placed))
    runtime = SimpleNamespace(
        live_names=lambda: {"sw-master-1", "sw-master-2", "sw-slave-1"}, has_capacity=_never_asked
    )
    actions = slave_seats.run(SLUG, config, swarm, runtime, {}, 0)
    assert placed == [(config, "slave-2")]
    assert actions == ["placed slave-2"]


def test_run_passes_the_real_config_store_and_runtime_through_to_place(
    swarm: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    swarm.put_agent(SLUG, _master_agent("sw-master-1", FRONT))
    swarm.seats.occupy(FRONT, "sw-master-1", at=1)
    config = swarm.config(SLUG)
    calls: list[tuple[Any, ...]] = []

    def fake_place(
        slug: str, cfg: SwarmConfig, store: RedisStore, runtime: Any, slave_bare: str, master: AgentRecord, now_ms: int
    ) -> tuple[str, bool]:
        calls.append((slug, cfg, store, runtime, slave_bare, master, now_ms))
        return "placed!", False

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


def test_master_of_slave_is_empty_off_a_bare_seat_that_is_not_slave_shaped() -> None:
    assert slave_seats.master_of_slave("eng") == ""


def test_place_resolves_front_through_seat_address_when_the_master_has_no_seat(
    swarm: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    master_agent = AgentRecord(
        "sw-master-1", "master", "master", seat="", harness="claude", model="opus", account="acc-1", effort="high"
    )
    config = swarm.config(SLUG)
    mos_calls: list[str] = []
    addr_calls: list[tuple[str, str]] = []
    front_calls: list[tuple[str, str, str]] = []
    assignment_calls: list[tuple[AgentRecord, bool]] = []

    def fake_master_of_slave(bare: str) -> str:
        mos_calls.append(bare)
        return "master-x"

    def fake_seat_address(slug: str, bare: str) -> str:
        addr_calls.append((slug, bare))
        return "resolved-seat"

    def fake_launch_front(slug: str, lane: str, seat: str) -> bool:
        front_calls.append((slug, lane, seat))
        return True

    def fake_launch_assignment(master: AgentRecord, front: bool) -> dict[str, Any]:
        assignment_calls.append((master, front))
        return {}

    monkeypatch.setattr(slave_seats, "master_of_slave", fake_master_of_slave)
    monkeypatch.setattr(slave_seats, "seat_address", fake_seat_address)
    monkeypatch.setattr(slave_seats, "launch_front", fake_launch_front)
    monkeypatch.setattr(slave_seats, "_launch_assignment", fake_launch_assignment)
    monkeypatch.setattr(seat_crons, "on_slave_placed", lambda *args: None)

    def fake_spawn(cfg: SwarmConfig, lane: str, name: str, task: dict[str, Any]) -> tick.Placed:
        return tick.Placed("local:pane", "claude", account="acc-1", model="opus", effort="high")

    runtime = SimpleNamespace(spawn=fake_spawn, retire=lambda agent: None)
    slave_seats._place(SLUG, config, swarm, runtime, "slave", master_agent, 777)

    assert mos_calls[0] == "slave"
    assert addr_calls[0] == (SLUG, "master-x")
    assert front_calls[0] == (SLUG, "master", "resolved-seat")
    assert assignment_calls[0] == (master_agent, True)


def test_place_carries_the_real_handoff_value_into_the_task_dict(
    swarm: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    master_agent = AgentRecord(
        "sw-master-1", "master", "master", seat=FRONT, harness="claude", model="opus", account="acc-1", effort="high"
    )
    swarm.put_agent(SLUG, master_agent)
    swarm.seats.occupy(FRONT, "sw-master-1", at=1)
    swarm.redis.set(swarm.key(SLUG, "handoff", "slave"), "earlier handoff notes")
    config = swarm.config(SLUG)
    tasks: list[dict[str, Any]] = []
    monkeypatch.setattr(seat_crons, "on_slave_placed", lambda *args: None)

    def fake_spawn(cfg: SwarmConfig, lane: str, name: str, task: dict[str, Any]) -> tick.Placed:
        tasks.append(task)
        return tick.Placed("local:pane", "claude", account="acc-1", model="opus", effort="high")

    runtime = SimpleNamespace(spawn=fake_spawn, retire=lambda agent: None)
    slave_seats._place(SLUG, config, swarm, runtime, "slave", master_agent, 777)

    assert tasks[0]["handoff"] == "earlier handoff notes"


def test_place_builds_the_seat_with_the_slave_lane_and_its_bare_label(
    swarm: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    master_agent = AgentRecord(
        "sw-master-1", "master", "master", seat=FRONT, harness="claude", model="opus", account="acc-1", effort="high"
    )
    swarm.put_agent(SLUG, master_agent)
    swarm.seats.occupy(FRONT, "sw-master-1", at=1)
    config = swarm.config(SLUG)
    calls: list[tuple[str, str]] = []
    real_seat = seat_spawn.Seat

    def recording_seat(lane: str, name: str) -> seat_spawn.Seat:
        calls.append((lane, name))
        return real_seat(lane, name)

    monkeypatch.setattr(seat_spawn, "Seat", recording_seat)
    monkeypatch.setattr(seat_crons, "on_slave_placed", lambda *args: None)

    def fake_spawn(cfg: SwarmConfig, lane: str, name: str, task: dict[str, Any]) -> tick.Placed:
        return tick.Placed("local:pane", "claude", account="acc-1", model="opus", effort="high")

    runtime = SimpleNamespace(spawn=fake_spawn, retire=lambda agent: None)
    slave_seats._place(SLUG, config, swarm, runtime, "slave-9", master_agent, 777)

    assert calls == [("slave", "slave-9")]


def test_place_passes_the_real_config_and_runtime_through_to_place_seat(
    swarm: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    master_agent = AgentRecord(
        "sw-master-1", "master", "master", seat=FRONT, harness="claude", model="opus", account="acc-1", effort="high"
    )
    swarm.put_agent(SLUG, master_agent)
    swarm.seats.occupy(FRONT, "sw-master-1", at=1)
    config = swarm.config(SLUG)
    calls: list[tuple[Any, ...]] = []
    real_place_seat = seat_spawn.place_seat

    def recording_place_seat(
        slug: str,
        cfg: SwarmConfig,
        store: RedisStore,
        runtime: Any,
        seat: seat_spawn.Seat,
        now_ms: int,
        prepare: Any,
    ) -> tuple[AgentRecord, tick.Placed]:
        calls.append((slug, cfg, store, runtime, seat, now_ms))
        return real_place_seat(slug, cfg, store, runtime, seat, now_ms, prepare)

    monkeypatch.setattr(seat_spawn, "place_seat", recording_place_seat)
    monkeypatch.setattr(seat_crons, "on_slave_placed", lambda *args: None)

    def fake_spawn(cfg: SwarmConfig, lane: str, name: str, task: dict[str, Any]) -> tick.Placed:
        return tick.Placed("local:pane", "claude", account="acc-1", model="opus", effort="high")

    runtime = SimpleNamespace(spawn=fake_spawn, retire=lambda agent: None)
    slave_seats._place(SLUG, config, swarm, runtime, "slave", master_agent, 777)

    assert calls == [(SLUG, config, swarm, runtime, seat_spawn.Seat("slave", "slave"), 777)]


def test_place_reports_the_occupied_seat_when_spawn_fails(swarm: RedisStore) -> None:
    master_agent = AgentRecord(
        "sw-master-1", "master", "master", seat=FRONT, harness="claude", model="opus", account="acc-1", effort="high"
    )
    swarm.put_agent(SLUG, master_agent)
    swarm.seats.occupy(FRONT, "sw-master-1", at=1)
    config = swarm.config(SLUG)

    def failing_spawn(cfg: SwarmConfig, lane: str, name: str, task: dict[str, Any]) -> None:
        raise RuntimeError("no room on the host")

    runtime = SimpleNamespace(spawn=failing_spawn, retire=lambda agent: None)
    message, failed = slave_seats._place(SLUG, config, swarm, runtime, "slave", master_agent, 777)

    assert message == f"slave spawn failed in seat {SLAVE_FRONT}: no room on the host"
    assert failed


def test_place_uses_the_known_occupant_record_for_the_seat_it_placed(
    swarm: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    master_agent = AgentRecord(
        "sw-master-1", "master", "master", seat=FRONT, harness="claude", model="opus", account="acc-1", effort="high"
    )
    config = swarm.config(SLUG)
    placed_seat_record = AgentRecord("sw-slave-9", "slave", "slave", seat=SLAVE_FRONT, conversation_id="")
    known = AgentRecord("sw-slave-9", "slave", "slave", seat=SLAVE_FRONT, conversation_id="kept-conversation")

    def fake_place_seat(
        slug: str,
        cfg: SwarmConfig,
        store: RedisStore,
        runtime: Any,
        seat: seat_spawn.Seat,
        now_ms: int,
        prepare: Any,
    ) -> tuple[AgentRecord, tick.Placed]:
        return placed_seat_record, tick.Placed("local:pane", "claude")

    monkeypatch.setattr(seat_spawn, "place_seat", fake_place_seat)
    monkeypatch.setattr(swarm, "execution_occupants", lambda slug: {SLAVE_FRONT: known})
    monkeypatch.setattr(seat_crons, "on_slave_placed", lambda *args: None)

    runtime = SimpleNamespace(retire=lambda agent: None)
    slave_seats._place(SLUG, config, swarm, runtime, "slave", master_agent, 777)

    record = next(a for a in swarm.agents(SLUG) if a.name == "sw-slave-9")
    assert record.conversation_id == "kept-conversation"


def _spawn_through_the_prompt_builder(
    swarm: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> tuple[str, list[dict[str, Any]], list[str]]:
    master_agent = AgentRecord(
        "sw-master-1", "master", "master", seat=FRONT, harness="claude", model="opus", account="acc-1", effort="high"
    )
    swarm.put_agent(SLUG, master_agent)
    swarm.seats.occupy(FRONT, "sw-master-1", at=1)
    config = swarm.config(SLUG)
    tasks: list[dict[str, Any]] = []
    texts: list[str] = []
    monkeypatch.setattr(seat_crons, "on_slave_placed", lambda *args: None)

    def building_spawn(cfg: SwarmConfig, lane: str, name: str, task: dict[str, Any]) -> tick.Placed:
        tasks.append(task)
        texts.append(prompt.build(cfg.slug, cfg.repo, lane, name, task, autonomy=cfg.autonomy))
        return tick.Placed("local:pane", "claude", account="acc-1", model="opus", effort="high")

    runtime = SimpleNamespace(spawn=building_spawn, retire=lambda agent: None)
    message, _ = slave_seats._place(SLUG, config, swarm, runtime, "slave", master_agent, 777)
    return message, tasks, texts


@pytest.mark.feature("slave-seat-spawn-prompt")
def test_place_spawns_a_slave_whose_prompt_renders_from_the_placed_record(
    swarm: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    result, _, texts = _spawn_through_the_prompt_builder(swarm, monkeypatch)

    assert result.startswith("spawned slave ")
    assert "slave of master sw-master-1" in texts[0]


@pytest.mark.feature("slave-seat-spawn-prompt")
def test_place_titles_the_slave_task_after_its_master(swarm: RedisStore, monkeypatch: pytest.MonkeyPatch) -> None:
    _, tasks, _ = _spawn_through_the_prompt_builder(swarm, monkeypatch)

    assert tasks[0]["title"] == "slave of master sw-master-1"


ENGINEER_STEPS = ("dev-cycle", "wt.sh new", "Red test, least code to green", "pull request into dev")


@pytest.mark.feature("slave-seat-opening-prompt")
def test_the_slave_opening_names_its_master_and_its_crons_and_no_engineer_code_steps(
    swarm: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, _, texts = _spawn_through_the_prompt_builder(swarm, monkeypatch)
    opening = texts[0]

    assert "Your master seat is master@sw, held by sw-master-1." in opening
    assert "Master loop" in opening
    assert "Slave report" in opening
    assert all(word in opening for word in ("verdicts", "canon", "operator questions"))
    assert [step for step in ENGINEER_STEPS if step in opening] == []


SLAVE_HANDOFF = "## Next\n- Read the inbox.\n"


def _slave_transfer(swarm: RedisStore) -> dict[str, Any]:
    predecessor = AgentRecord("sw-slave-1", "slave", "slave", state="finished", seat=SLAVE_FRONT)
    return transfers.record(swarm, SLUG, predecessor, "context", SLAVE_HANDOFF, 5)


def _placed_slave(swarm: RedisStore) -> AgentRecord:
    return next(a for a in swarm.agents(SLUG) if a.lane == "slave")


@pytest.mark.feature("slave-successor-transfer")
def test_a_placed_slave_successor_confirms_the_handoff_its_predecessor_left(
    swarm: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    row = _slave_transfer(swarm)
    _spawn_through_the_prompt_builder(swarm, monkeypatch)

    confirmed = transfers.confirm(swarm, SLUG, row["id"], _placed_slave(swarm), "Read the inbox.", 900)

    assert confirmed["continuity"]["state"] == "confirmed"


@pytest.mark.feature("slave-successor-transfer")
def test_a_slave_successor_is_told_to_confirm_the_transfer_it_took(
    swarm: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    row = _slave_transfer(swarm)
    _, tasks, texts = _spawn_through_the_prompt_builder(swarm, monkeypatch)

    assert tasks[0]["transfer"]["id"] == row["id"]
    assert tasks[0]["handoff"] == SLAVE_HANDOFF
    assert f"confirm-handoff {row['id']}" in texts[0]


@pytest.mark.feature("slave-successor-transfer")
def test_a_slave_successor_takes_only_its_own_seat_transfer(swarm: RedisStore, monkeypatch: pytest.MonkeyPatch) -> None:
    row = _slave_transfer(swarm)
    stranger = AgentRecord("sw-eng-1", "eng", "slave", state="finished", seat=f"eng-1@{SLUG}")
    foreign = transfers.record(swarm, SLUG, stranger, "context", SLAVE_HANDOFF, 6)
    _, tasks, _ = _spawn_through_the_prompt_builder(swarm, monkeypatch)

    assert tasks[0]["transfer"]["id"] == row["id"]
    assert transfers.get(swarm, SLUG, foreign["id"])["successor"] == ""


@pytest.mark.feature("slave-successor-transfer")
def test_a_broken_slave_launch_fails_its_transfer_and_the_next_placement_takes_the_retry(
    swarm: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    row = _slave_transfer(swarm)
    raw = "clone of https://deploy@git.example/repo.git failed with API_KEY=" + "k" * 16 + " set"
    name, task = _place_after_one_failed_spawn(swarm, monkeypatch, RuntimeError(raw))

    confirmed = transfers.confirm(swarm, SLUG, task["transfer"]["id"], _placed_slave(swarm), "Read the inbox.", 900)

    assert transfers.get(swarm, SLUG, row["id"])["binding"]["state"] == "absent"
    assert (
        transfers.get(swarm, SLUG, row["id"])["binding"]["reason"]
        == "clone of https://git.example/repo.git failed with [REDACTED:generic_secret] set"
    )
    assert confirmed["retry_of"] == row["id"]
    assert confirmed["successor"] == name
    assert confirmed["continuity"]["state"] == "confirmed"


@pytest.mark.feature("slave-successor-transfer")
def test_a_capacity_refused_slave_spawn_hands_its_transfer_to_the_next_placement(
    swarm: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    row = _slave_transfer(swarm)
    refusal = tick.SpawnError("no listed master hive is live: root", "unavailable")
    name, task = _place_after_one_failed_spawn(swarm, monkeypatch, refusal)

    confirmed = transfers.confirm(swarm, SLUG, row["id"], _placed_slave(swarm), "Read the inbox.", 900)

    assert task["transfer"]["id"] == row["id"]
    assert confirmed["binding"] == {"state": "pending"}
    assert confirmed["successor"] == name
    assert len(transfers.list_transfers(swarm, SLUG)) == 1


def _slave_master(swarm: RedisStore) -> AgentRecord:
    master_agent = AgentRecord(
        "sw-master-1", "master", "master", seat=FRONT, harness="claude", model="opus", account="acc-1", effort="high"
    )
    swarm.put_agent(SLUG, master_agent)
    return master_agent


@pytest.mark.feature("slave-successor-transfer")
def test_a_capacity_refused_slave_spawn_reports_a_wait_and_not_a_failure(swarm: RedisStore) -> None:
    master_agent = _slave_master(swarm)
    row = _slave_transfer(swarm)
    refusal = tick.SpawnError("no listed master hive is live: root", "unavailable")

    def refused(cfg: SwarmConfig, lane: str, name: str, task: dict[str, Any]) -> None:
        raise refusal

    runtime = SimpleNamespace(spawn=refused, retire=lambda agent: None)
    result = slave_seats._place(SLUG, swarm.config(SLUG), swarm, runtime, "slave", master_agent, 777)

    assert result == (f"slave seat {SLAVE_FRONT} waits: {refusal}", False)
    assert transfers.get(swarm, SLUG, row["id"])["successor"] == ""
    assert transfers.get(swarm, SLUG, row["id"])["binding"] == {"state": "pending"}
    assert slave_seats.respawn_records(swarm, SLUG) == {}


@pytest.mark.feature("slave-successor-transfer")
def test_a_capacity_refused_slave_spawn_redacts_its_launch_error_in_the_wait_line(swarm: RedisStore) -> None:
    master_agent = _slave_master(swarm)
    _slave_transfer(swarm)
    secret = "k" * 16
    bearer = "b" * 24
    refusal = tick.SpawnError(f"no listed master hive is live: root API_KEY={secret} Bearer {bearer}", "unavailable")

    def refused(cfg: SwarmConfig, lane: str, name: str, task: dict[str, Any]) -> None:
        raise refusal

    runtime = SimpleNamespace(spawn=refused, retire=lambda agent: None)
    result = slave_seats._place(SLUG, swarm.config(SLUG), swarm, runtime, "slave", master_agent, 777)

    assert result == (
        f"slave seat {SLAVE_FRONT} waits: no listed master hive is live: root [REDACTED:generic_secret] "
        "[REDACTED:bearer_value]",
        False,
    )
    assert secret not in result[0]
    assert bearer not in result[0]


@pytest.mark.feature("slave-successor-transfer")
def test_a_failure_after_the_slave_spawned_hands_its_transfer_back_without_a_retry(
    swarm: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.swarm_v2.runtime import codex

    row = _slave_transfer(swarm)
    master_agent = _slave_master(swarm)

    def broken_admission(*args: Any, **kwargs: Any) -> AgentRecord:
        raise RuntimeError("admission broke")

    monkeypatch.setattr(codex, "admit_legacy", broken_admission)
    placed = tick.Placed("local:pane", "claude", account="acc-1", model="opus", effort="high")
    runtime = SimpleNamespace(spawn=lambda *args: placed, retire=lambda agent: None)
    message, failed = slave_seats._place(SLUG, swarm.config(SLUG), swarm, runtime, "slave", master_agent, 777)

    kept = transfers.get(swarm, SLUG, row["id"])
    assert (message, failed) == (f"slave spawn failed in seat {SLAVE_FRONT}: admission broke", True)
    assert kept["successor"] == ""
    assert kept["binding"] == {"state": "pending"}
    assert len(transfers.list_transfers(swarm, SLUG)) == 1
    assert slave_seats.respawn_records(swarm, SLUG)[SLAVE_FRONT]["failures"] == 1


@pytest.mark.feature("slave-successor-transfer")
def test_a_seat_failure_that_names_no_spawn_fails_the_slave_transfer(
    swarm: RedisStore, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = seat_spawn.place_seat

    def unmarked(*args: Any) -> Any:
        try:
            return real(*args)
        except seat_spawn.SeatFailed as failed:
            raise seat_spawn.SeatFailed(failed.record, failed.error) from failed.error

    def broken(cfg: SwarmConfig, lane: str, name: str, task: dict[str, Any]) -> None:
        raise RuntimeError("the launch broke")

    monkeypatch.setattr(seat_spawn, "place_seat", unmarked)
    row = _slave_transfer(swarm)
    master_agent = _slave_master(swarm)
    runtime = SimpleNamespace(spawn=broken, retire=lambda agent: None)
    slave_seats._place(SLUG, swarm.config(SLUG), swarm, runtime, "slave", master_agent, 777)

    assert transfers.get(swarm, SLUG, row["id"])["binding"]["state"] == "absent"


def _place_after_one_failed_spawn(
    swarm: RedisStore, monkeypatch: pytest.MonkeyPatch, error: Exception
) -> tuple[str, dict[str, Any]]:
    master_agent = AgentRecord(
        "sw-master-1", "master", "master", seat=FRONT, harness="claude", model="opus", account="acc-1", effort="high"
    )
    swarm.put_agent(SLUG, master_agent)
    swarm.seats.occupy(FRONT, "sw-master-1", at=1)
    config = swarm.config(SLUG)
    monkeypatch.setattr(seat_crons, "on_slave_placed", lambda *args: None)
    spawns: list[tuple[str, dict[str, Any]]] = []

    def failing_once(cfg: SwarmConfig, lane: str, name: str, task: dict[str, Any]) -> tick.Placed:
        spawns.append((name, task))
        if len(spawns) == 1:
            raise error
        return tick.Placed("local:pane", "claude", account="acc-1", model="opus", effort="high")

    runtime = SimpleNamespace(spawn=failing_once, retire=lambda agent: None)
    slave_seats._place(SLUG, config, swarm, runtime, "slave", master_agent, 777)
    slave_seats._place(SLUG, config, swarm, runtime, "slave", master_agent, 888)
    return spawns[1]
