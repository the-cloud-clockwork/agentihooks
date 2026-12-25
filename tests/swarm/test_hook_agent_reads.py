"""The hooks around a tool call and the stop check read the rows they need by name, however many agents a swarm lists."""

from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from hooks.context import hive_join
from scripts.gates import claim_stop
from scripts.gates.base import Who
from scripts.hive import join_checks, join_report
from scripts.routing import reservation
from scripts.swarm import fencing
from scripts.swarm import store as swarm_store
from scripts.swarm.store import MASTER, AgentRecord, RedisStore, SwarmConfig
from scripts.swarm_v2 import masters
from tests.store_double import StoreDouble

pytestmark = pytest.mark.unit

SLUG = "sw"
FEW, MANY = 3, 60
LONG = "x" * 3000


def seat(store: RedisStore, lane: str, address: str, occupy: bool = True, **fields: Any) -> AgentRecord:
    record = AgentRecord(
        store.next_name(SLUG, lane), lane, address.partition("@")[0], seat=address, hive="worker", harness="claude"
    )
    agent = store.start_execution(SLUG, replace(record, input_prompt=LONG, **fields))
    store.put_agent(SLUG, agent)
    if occupy:
        store.seats.occupy(address, agent.name, 1)
    return agent


def swarm(workers: int = 0, layout: str = fencing.RECORDS) -> tuple[RedisStore, list[AgentRecord]]:
    store = RedisStore(StoreDouble())
    store.create(SwarmConfig(SLUG, "/repo", max_eng=1, max_ci=0))
    if layout == fencing.RECORDS:
        fencing.migrate_records(store, SLUG, writers_upgraded=True)
    return store, [seat(store, "eng", f"eng-{number}@{SLUG}") for number in range(1, workers + 1)]


def reopened(store: RedisStore) -> RedisStore:
    """The store as a new process opens it, which holds no copy of an earlier read."""
    return RedisStore(StoreDouble(store.redis.server))


@pytest.fixture
def whole_reads(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """The name below which each read of every part of a value asked."""
    from tests.store_double_client import MemoryRecords

    asked: list[str] = []
    below: Any = vars(MemoryRecords)["_below"]

    async def counted(records: Any, wanted: str, beside: str, revision: int) -> Any:
        asked.append(wanted)
        return await below(records, wanted, beside, revision)

    monkeypatch.setattr(MemoryRecords, "_below", counted)
    return asked


def requests_of(store: RedisStore, run: Callable[[RedisStore], object], whole_reads: list[str]) -> int:
    """The requests of one run in a new process, which reads no value whole."""
    opened = reopened(store)
    server: Any = store.redis.server
    before = server.requests
    whole_reads.clear()
    run(opened)
    assert whole_reads == []
    return server.requests - before


@pytest.mark.feature("hooks-read-own-agent-rows")
def test_a_list_read_whole_is_seen_here(whole_reads: list[str]) -> None:
    store, _ = swarm(MANY)
    whole_reads.clear()
    assert len(reopened(store).agents(SLUG)) == MANY
    assert len(whole_reads) == 2


@pytest.mark.feature("hooks-read-own-agent-rows")
def test_the_hook_after_a_tool_reads_only_its_own_row(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, whole_reads: list[str]
) -> None:
    checks = dict.fromkeys((*join_report.REQUIRED, *join_report.OPTIONAL), True)
    monkeypatch.setattr(join_checks, "startup", lambda *_: checks)
    monkeypatch.setenv("AGENTIHOOKS_HIVE_ID", "worker")
    monkeypatch.setenv("AGENTIHOOKS_SWARM", SLUG)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path))
    asked: dict[tuple[str, int], int] = {}

    def after_a_tool(opened: RedisStore) -> None:
        monkeypatch.setattr(swarm_store, "connect", lambda *_: opened)
        hive_join.run({"session_id": "session"}, "tool")

    for count in (FEW, MANY):
        store, agents = swarm(count)
        monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", agents[1].name)
        asked["missing report", count] = requests_of(store, after_a_tool, whole_reads)
        assert join_report.read(store.redis, agents[1])["session_id"] == "session"
        assert join_report.read(store.redis, agents[0]) == {}
        asked["report written", count] = requests_of(store, after_a_tool, whole_reads)
    print("store requests of the hook after a tool", asked)
    for report in ("missing report", "report written"):
        assert asked[report, MANY] == asked[report, FEW]


@pytest.mark.feature("hooks-read-own-agent-rows")
def test_the_live_master_look_up_before_a_tool_reads_only_the_master_rows(
    monkeypatch: pytest.MonkeyPatch, whole_reads: list[str]
) -> None:
    asked: dict[int, int] = {}

    def before_a_tool(opened: RedisStore) -> None:
        monkeypatch.setattr(swarm_store, "connect", lambda *_: opened)
        gate = reservation.slot_gate("claude", {})
        assert (gate.accounts, gate.answered) == (frozenset({"held"}), True)

    for count in (FEW, MANY):
        store, _ = swarm(count)
        seat(store, MASTER, f"{MASTER}@{SLUG}", account="held")
        asked[count] = requests_of(store, before_a_tool, whole_reads)
    print("store requests of the live master look up", asked)
    assert asked[MANY] == asked[FEW]


@pytest.mark.feature("hooks-read-own-agent-rows")
@pytest.mark.parametrize(("state", "ended"), [("working", False), ("finished", True)])
def test_the_stop_check_reads_only_the_row_of_the_agent_that_stops(
    whole_reads: list[str], state: str, ended: bool
) -> None:
    store, agents = swarm(MANY)
    store.put_agent(SLUG, replace(agents[1], state=state))
    who = Who(name=agents[1].name, swarm=SLUG, lane="eng", task=agents[1].task)

    def stop(opened: RedisStore) -> None:
        assert claim_stop.parked_by(opened, who, {"parked_on": "t9"}) is ended
        assert claim_stop.accepted_handoff(opened, who) is False

    requests_of(store, stop, whole_reads)


@pytest.mark.feature("hooks-read-own-agent-rows")
@pytest.mark.parametrize("layout", [fencing.DOCUMENT, fencing.RECORDS])
def test_the_rows_read_by_name_are_the_rows_of_the_list(layout: str) -> None:
    store, agents = swarm(FEW, layout)
    store.put_agent(SLUG, replace(agents[0], state="finished"))
    store.put_agent(SLUG, replace(agents[1], desired_route_kind="api", idle_ticks=4))
    listed = store.agents(SLUG)
    assert [agent.execution_id for agent in listed] == [agent.execution_id for agent in agents]
    assert store.agents_named(SLUG, [agent.name for agent in reversed(agents)]) == listed
    assert store.agents_named(SLUG, [agents[1].name, "engineer@nobody", ""]) == [listed[1]]
    assert store.agents_named(SLUG, []) == []


@pytest.mark.feature("hooks-read-own-agent-rows")
def test_a_swarm_kept_in_one_document_has_it_read_once_for_all_the_names(monkeypatch: pytest.MonkeyPatch) -> None:
    store, agents = swarm(FEW, fencing.DOCUMENT)
    read: list[tuple[str, ...]] = []
    sections: Any = fencing.WholeDocumentRecords.sections

    def counted(records: Any, slug: str, names: tuple[str, ...]) -> Any:
        read.append(names)
        return sections(records, slug, names)

    monkeypatch.setattr(fencing.WholeDocumentRecords, "sections", counted)
    assert len(store.agents_named(SLUG, [agent.name for agent in agents])) == FEW
    assert read == [(fencing.BY_NAME, "executions")]


def _nobody(store: RedisStore) -> None:
    assert store.seats.occupant(f"{MASTER}@{SLUG}").occupant == ""


def _lead_and_second(store: RedisStore) -> AgentRecord:
    seat(store, MASTER, f"{MASTER}@{SLUG}")
    return seat(store, MASTER, f"{MASTER}-2@{SLUG}")


def _exited(store: RedisStore) -> None:
    gone = _lead_and_second(store)
    store.seats.record_exit(gone.name, gone.seat, "ended")


def _finished(store: RedisStore) -> None:
    store.put_agent(SLUG, replace(_lead_and_second(store), state="finished"))


def _retired(store: RedisStore) -> None:
    masters.MasterSeats(store.redis).retire(SLUG, _lead_and_second(store).seat, 1)


def _unseated_lead(store: RedisStore) -> None:
    seat(store, MASTER, f"{MASTER}@{SLUG}", occupy=False)


def _row_dropped(store: RedisStore) -> None:
    store.redis.hdel(store.key(SLUG, "agents"), _lead_and_second(store).name)


@pytest.mark.feature("hooks-read-own-agent-rows")
@pytest.mark.parametrize("layout", [fencing.DOCUMENT, fencing.RECORDS])
@pytest.mark.parametrize(
    ("made", "seats"),
    [
        (_nobody, []),
        (_lead_and_second, ["master", "master-2"]),
        (_unseated_lead, ["master"]),
        (_exited, ["master"]),
        (_finished, ["master"]),
        (_retired, ["master"]),
        (_row_dropped, ["master"]),
    ],
    ids=["none", "above the count", "not seated yet", "exited", "finished", "retired", "row dropped"],
)
def test_the_rows_of_the_seat_holders_name_the_live_masters_the_whole_list_names(
    made: Callable[[RedisStore], object], seats: list[str], layout: str
) -> None:
    store, _ = swarm(FEW, layout)
    made(store)
    found = masters.held(store.redis, SLUG, masters.seat_holders(store, SLUG))
    assert [address.partition("@")[0] for address in found] == seats
    assert found == masters.held(store.redis, SLUG, store.agents(SLUG))
