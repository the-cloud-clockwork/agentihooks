"""A hub claim on NATS records: few requests, granted once, and never a claim without its execution."""

import itertools
import json
import re
import time
from collections.abc import Callable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor, wait
from contextlib import contextmanager
from datetime import UTC, datetime
from threading import Barrier, Event, local
from traceback import extract_stack
from types import SimpleNamespace
from typing import Any, cast

import pytest

from scripts.hive import admission as hive_admission
from scripts.hive import lane_places, pod_identity, registry
from scripts.hub import admission
from scripts.inbox import record_layout, records, store_calls
from scripts.inbox.record_store import joined
from scripts.swarm import admission_view, capacity, expert_lineage, fencing, launch_check, offer_quota
from scripts.swarm import store as swarm_store
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
from tests.events.nats_server import running
from tests.helpers.narrow_ledger import DocLedger
from tests.hub.test_admission import SLUG, ask, claimant_only
from tests.inbox.records_backend import opened
from tests.swarm.test_expert_mission import GOOD
from tests.swarm.test_readiness import doc, snapshot, task

MOST_IN_A_ROW = 25
MOST_FOR_ACCOUNTS = 14
MOST_FOR_A_CLAIM = 6
MOST_FOR_AN_EXECUTION = 4
MOST_FOR_THE_PLACEMENT = 7
_names = itertools.count()


class HubDied(BaseException):
    """The hub process ends here: nothing after it runs, no cleanup either."""


@pytest.fixture(scope="module")
def url(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    with running(tmp_path_factory.mktemp("one-write") / "nats") as found:
        yield found


@contextmanager
def swarm(url: str, max_agents: int = 0) -> Iterator[SimpleNamespace]:
    """A swarm of two open tasks and a maker of hubs that all admit from its store and ledger."""
    with opened(url, f"claim-{next(_names)}") as client:
        store = RedisStore(client)
        store.create(SwarmConfig(SLUG, "/repo", 2, 2, max_agents=max_agents))
        found = doc([task("t1"), task("t2")])
        ledger: Any = DocLedger(found)
        source = SimpleNamespace(slugs=lambda: [SLUG], snapshot=lambda slug: snapshot(found, claimed=[]))

        def hub() -> admission.Admission:
            admitter = admission.Admission(store, ledger, cast(Any, source))
            admitter.view = admission_view.Narrow(lambda: store, ledger, claims=claimant_only)
            return admitter

        yield SimpleNamespace(store=store, hub=hub, rows={row["id"]: row for row in found["tasks"]})


def running_on(store: RedisStore, task_id: str) -> list[str]:
    return [agent.name for agent in store.execution_registry.agents(SLUG) if agent.task == task_id]


def at_once(*asks: Callable[[], Any]) -> list[Any]:
    start = Barrier(len(asks))

    def run(one: Callable[[], Any]) -> Any:
        start.wait(10)
        return one()

    with ThreadPoolExecutor(len(asks)) as pool:
        return list(pool.map(run, asks))


@pytest.mark.feature("hub-claim-one-write")
def test_a_whole_claim_makes_few_requests_one_after_another(url: str, monkeypatch: pytest.MonkeyPatch) -> None:
    run, asked = records.Records._run, list[str]()

    def named(self: Any, call: Any) -> Any:
        callers = [frame.name for frame in extract_stack() if "/scripts/inbox/record" not in frame.filename]
        asked.append(" < ".join(reversed(callers[-6:-1])))
        return run(self, call)

    with swarm(url) as rig:
        hub, count = rig.hub(), store_calls.Count()
        assert hub.admit(SLUG, ask(task="t2")) is not None
        monkeypatch.setattr(records.Records, "_run", named)
        with store_calls.into(count):
            assert hub.admit(SLUG, ask()) is not None
        assert count.in_row <= MOST_IN_A_ROW, "\n".join(asked)


@pytest.mark.feature("claim-waits-side-by-side")
def test_the_steps_of_a_claim_read_no_agent_list_whole_that_was_read_ahead(
    url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(record_layout, "INLINE_ITEMS", 0)
    with swarm(url) as rig:
        hub = rig.hub()
        assert hub.admit(SLUG, ask(task="t2")) is not None
        rig.store.redis.forget()
        aside, first_refusal, below = hub._aside, hub._first_refusal, records.Records.below
        started, whole = list[Future[Any]](), list[str]()

        def beside(read: Callable[[], Any]) -> Future[Any]:
            started.append(aside(read))
            return started[-1]

        def once_read(*args: Any) -> Any:
            assert not wait(started, 10).not_done
            whole.clear()
            return first_refusal(*args)

        def counted(self: Any, root: str, beside: str = "", revision: int = 0) -> Any:
            if joined() is not None:
                whole.append(root)
            return below(self, root, beside, revision)

        monkeypatch.setattr(hub, "_aside", beside)
        monkeypatch.setattr(hub, "_first_refusal", once_read)
        monkeypatch.setattr(records.Records, "below", counted)

        assert hub.admit(SLUG, ask()) is not None
        assert [root for root in whole if ".agents." in root or ".executions." in root] == []


@pytest.mark.feature("claim-waits-side-by-side")
def test_the_check_whether_a_task_is_claimed_borrows_the_agent_lists_read_ahead(
    url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(record_layout, "INLINE_ITEMS", 0)
    with swarm(url) as rig:
        hub = rig.hub()
        assert hub.admit(SLUG, ask(task="t2")) is not None
        hub.view = admission_view.Narrow(lambda: rig.store, hub.ledger, claims=admission_view.claimed)
        rig.store.redis.forget()
        aside, snapshot_of, first_refusal = hub._aside, hub.view._snapshot, hub._first_refusal
        below = records.Records.below
        started, whole, judged = list[Future[Any]](), list[str](), list[list[str]]()

        def beside(read: Callable[[], Any]) -> Future[Any]:
            started.append(aside(read))
            return started[-1]

        def once_read(*args: Any) -> Any:
            assert not wait(started, 10).not_done
            whole.clear()
            return snapshot_of(*args)

        def after_withdrawal(*args: Any) -> Any:
            judged.append([root for root in whole if ".agents." in root or ".executions." in root])
            return first_refusal(*args)

        def counted(self: Any, root: str, beside: str = "", revision: int = 0) -> Any:
            if joined() is not None:
                whole.append(root)
            return below(self, root, beside, revision)

        monkeypatch.setattr(hub, "_aside", beside)
        monkeypatch.setattr(hub.view, "_snapshot", once_read)
        monkeypatch.setattr(hub, "_first_refusal", after_withdrawal)
        monkeypatch.setattr(records.Records, "below", counted)

        assert hub.admit(SLUG, ask()) is not None
        assert judged == [[]]


@pytest.mark.feature("hub-claim-one-write")
def test_the_write_of_a_claim_asks_for_what_a_name_is_made_from_together(
    url: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(record_layout, "INLINE_ITEMS", 0)
    with swarm(url) as rig:
        hub = rig.hub()
        first = hub.admit(SLUG, ask(task="t2"))
        capsys.readouterr()
        second = hub.admit(SLUG, ask())

    in_a_row = {
        step: int(count) for step, count in re.findall(r" (claim|execution)=\d+/(\d+)/\d+", capsys.readouterr().out)
    }
    assert in_a_row["claim"] <= MOST_FOR_A_CLAIM, in_a_row
    assert in_a_row["execution"] <= MOST_FOR_AN_EXECUTION, in_a_row
    assert first is not None and second is not None
    assert len({first["name"], second["name"]}) == 2


@pytest.mark.feature("hub-claim-one-write")
def test_the_first_checks_of_a_handed_off_task_ask_for_its_last_agent_together(
    url: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(record_layout, "INLINE_ITEMS", 0)
    monkeypatch.setenv("AGENTIHOOKS_STATE_BACKEND", "redis")
    monkeypatch.setenv(pod_identity.SETTING, "true")
    with swarm(url) as rig:
        store, now = rig.store, datetime.now(UTC)
        fencing.migrate_records(store, SLUG, writers_upgraded=True)
        for hive in ("hive-a", "hive-b"):
            registry.beat(store.redis, hive, {"heartbeat_at": round(now.timestamp() * 1000)})
        registry.join(store.redis, "hive-a", "pod-0", round(now.timestamp() * 1000))
        hub = rig.hub()
        first = hub.admit(SLUG, ask(member="pod-0"))
        assert first is not None
        store.put_handoff(SLUG, "t1", "carry on", envelope={"agent": first["name"], "time": now.isoformat()})
        assert hub.reopen(SLUG, ask(member="pod-0")) is True
        assert store.execution_registry.archive(SLUG) == 1
        again = ask(hive="hive-b", generation=rig.rows["t1"]["claim_generation"])
        hub._hold(SLUG, again, "no free seat")
        store.redis.set(f"{registry.key('hive-b')}:sessions", json.dumps({"claude:one": 1}))
        store.redis.forget()
        capsys.readouterr()
        second = hub.admit(SLUG, again)

    found = re.search(r" placement=\d+/(\d+)/\d+", line := capsys.readouterr().out)
    assert second is not None and second["hive"] == "hive-b"
    assert found is not None and int(found[1]) <= MOST_FOR_THE_PLACEMENT, line


@pytest.mark.feature("hub-claim-one-write")
def test_the_accounts_of_a_claim_take_few_requests_however_many_swarms_and_hives_there_are(
    url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The account rows are read on a thread of their own, so the count of the claim's own thread misses them. The hub
    tests put free accounts in place of the reading, so the real one is put back."""
    run, asked = records.Records._run, list[str]()
    rows: list[Any] = []

    def named(self: Any, call: Any) -> Any:
        callers = [frame.name for frame in extract_stack() if "/scripts/inbox/record" not in frame.filename]
        if "_accounts" in callers:
            asked.append(" < ".join(reversed(callers[-6:-1])))
        return run(self, call)

    def read(environ: dict[str, str], now: float, refresh: bool = False, redis: Any = None) -> Any:
        rows.append(cast(Any, capacity).accounts(environ, now, refresh=refresh, redis=redis))
        return rows[-1]

    monkeypatch.setenv("AGENTIHOOKS_STATE_BACKEND", "redis")
    monkeypatch.setattr(offer_quota, "accounts", read)
    with swarm(url) as rig:
        store, now = rig.store, int(time.time() * 1000)
        monkeypatch.setattr(swarm_store, "connect", lambda environ=None: store)
        slot = {"harness": "claude", "account": "one", "kind": "subscription", "cap": 5}
        for hive in ("hive-a", "hive-b", "hive-c", "hive-d"):
            registry.update(store.redis, hive, ["max-agents=8"])
            registry.beat(store.redis, hive, {"heartbeat_at": now, "slots": [slot]})
            store.redis.set(f"{registry.key(hive)}:sessions", json.dumps({"claude:one": 1}))
        for slug in (SLUG, "second", "third"):
            if slug != SLUG:
                store.create(SwarmConfig(slug, "/repo", 2, 2))
            master = AgentRecord(
                f"master@{slug}-1", "master", "", seat=f"master@{slug}", harness="claude", account="two"
            )
            store.seats.occupy(master.seat, master.name, now)
            store.put_agent(slug, master)
        hub = rig.hub()
        monkeypatch.setattr(records.Records, "_run", named)
        hub.admit(SLUG, ask())

    assert [(row.harness, row.name, row.sessions) for row in rows[0]] == [("claude", "one", 4)]
    assert 0 < len(asked) <= MOST_FOR_ACCOUNTS, "\n".join([f"{len(asked)} requests", *asked])


@pytest.mark.feature("claim-waits-side-by-side")
def test_a_waiting_expert_costs_a_claim_no_read_for_each_hive(url: str, monkeypatch: pytest.MonkeyPatch) -> None:
    run, asked = records.Records._run, list[list[str]]()

    def named(self: Any, call: Any) -> Any:
        callers = [frame.name for frame in extract_stack() if "/scripts/inbox/record" not in frame.filename]
        if "_expert_waiting" in callers:
            asked.append(callers)
        return run(self, call)

    def scanned(hives: int) -> list[list[str]]:
        with swarm(url, max_agents=50) as rig:
            store, now = rig.store, int(time.time() * 1000)
            monkeypatch.setattr(swarm_store, "connect", lambda environ=None: store)
            slot = {"harness": "claude", "account": "one", "kind": "subscription", "cap": 5}
            for hive in (f"hive-{number}" for number in range(hives)):
                registry.update(store.redis, hive, ["max-agents=8"])
                registry.beat(store.redis, hive, {"heartbeat_at": now, "slots": [slot], "repos": ["/repo"]})
                store.redis.set(f"{registry.key(hive)}:sessions", json.dumps({"claude:one": 1}))
            expert_lineage.start(store, SLUG, GOOD, "/missions/batch.md", "high", "master@a1b2c3-0001", now)
            hub, asides = rig.hub(), list[Future[Any]]()
            aside = hub._aside

            def beside(read: Callable[[], Any]) -> Future[Any]:
                asides.append(aside(read))
                return asides[-1]

            monkeypatch.setattr(hub, "_aside", beside)
            assert hub.admit(SLUG, ask(hive="hive-0", task="t2")) is not None
            assert not wait(asides, 30).not_done
            asked.clear()
            with monkeypatch.context() as patched:
                patched.setattr(records.Records, "_run", named)
                answer = hub.admit(SLUG, ask(hive="hive-0"))
                assert not wait(asides, 30).not_done
            assert answer is not None and answer["hive"] == "hive-0"
            return [*asked]

    monkeypatch.setenv("AGENTIHOOKS_STATE_BACKEND", "redis")
    few, many = scanned(2), scanned(8)

    assert few
    assert sum("_full" in callers for callers in many) == 0
    assert len(many) - len(few) < 8 - 2, "\n".join(" < ".join(reversed(callers[-6:-1])) for callers in many)


@pytest.mark.feature("hub-claim-one-write")
def test_one_task_asked_for_by_two_hives_at_once_is_granted_once(url: str) -> None:
    with swarm(url) as rig:
        first, second = rig.hub(), rig.hub()
        answers = at_once(
            lambda: first.admit(SLUG, ask(hive="hive-a")),
            lambda: second.admit(SLUG, ask(hive="hive-b")),
        )
        granted = [answer for answer in answers if answer and "name" in answer]
        assert [answer["name"] for answer in granted] == running_on(rig.store, "t1")
        assert len(granted) == 1


@pytest.mark.feature("hub-claim-one-write")
def test_an_aborted_claim_does_not_release_the_other_hives_committed_execution(
    url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    with swarm(url) as rig:
        first, second = rig.hub(), rig.hub()
        together, won, losing = Barrier(2), Event(), local()
        before_first, before_second = first._taken, second._taken
        commit, conflicts = records.Records.commit, [2]
        claiming = admission.claiming_key(first._key(SLUG, ask()))

        def first_taken(*args: Any) -> Any:
            answer = before_first(*args)
            together.wait(10)
            return answer

        def second_taken(*args: Any) -> Any:
            answer = before_second(*args)
            if not getattr(losing, "claim", False):
                together.wait(10)
            losing.claim = True
            return answer

        def conflicted(self: Any, step: records.Step) -> None:
            if conflicts[0] and getattr(losing, "claim", False):
                keys = [":".join(records.parts_of(name)[1:]) for name in step.writes]
                if claiming in keys:
                    assert won.wait(10)
                    conflicts[0] -= 1
                    raise records.StateConflict("the losing snapshot moved")
            commit(self, step)

        def winner() -> Any:
            try:
                return first.admit(SLUG, ask(hive="hive-a"))
            finally:
                won.set()

        monkeypatch.setattr(first, "_taken", first_taken)
        monkeypatch.setattr(second, "_taken", second_taken)
        monkeypatch.setattr(records.Records, "commit", conflicted)
        answers = at_once(winner, lambda: second.admit(SLUG, ask(hive="hive-b")))
        granted = [answer for answer in answers if answer and "name" in answer]
        assert conflicts == [0]
        assert len(granted) == 1
        assert [answer["name"] for answer in granted] == running_on(rig.store, "t1")
        assert rig.store.claimant(SLUG, "t1") == granted[0]["name"]


@pytest.mark.feature("hub-claim-one-write")
def test_the_last_place_of_a_swarm_goes_to_one_of_two_claims_at_once(url: str) -> None:
    with swarm(url, max_agents=1) as rig:
        first, second = rig.hub(), rig.hub()
        answers = at_once(
            lambda: first.admit(SLUG, ask(hive="hive-a")),
            lambda: second.admit(SLUG, ask(hive="hive-b", task="t2")),
        )
        assert len([answer for answer in answers if answer and "name" in answer]) == 1
        assert {hive_admission.HELD: "1 of 1 agents in the swarm"} in answers
        assert len(running_on(rig.store, "t1") + running_on(rig.store, "t2")) == 1


@pytest.mark.feature("hub-admission-lane-cap")
def test_the_last_place_of_a_lane_goes_to_one_of_two_claims_at_once(url: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(lane_places, "HOLDS", True)
    with swarm(url) as rig:
        rig.store.update(SLUG, max_eng=1, scaling="manual")
        first, second = rig.hub(), rig.hub()
        answers = at_once(
            lambda: first.admit(SLUG, ask(hive="hive-a")),
            lambda: second.admit(SLUG, ask(hive="hive-b", task="t2")),
        )
        assert len([answer for answer in answers if answer and "name" in answer]) == 1
        assert "1 of 1 eng agents" in [answer.get(hive_admission.HELD) for answer in answers if answer]
        assert len(running_on(rig.store, "t1") + running_on(rig.store, "t2")) == 1


@pytest.mark.feature("hub-claim-one-write")
@pytest.mark.parametrize("moves", [1, 2])
def test_a_claim_reads_once_more_when_the_agent_list_moved_and_is_refused_when_it_moved_again(
    url: str, monkeypatch: pytest.MonkeyPatch, moves: int
) -> None:
    with swarm(url) as rig:
        agents, claim = rig.store.key(SLUG, "agents"), rig.store.key(SLUG, "claim", "t1")
        commit, left = records.Records.commit, [moves]

        def moved_first(self: Any, step: records.Step) -> None:
            if left[0] and any(claim_of(name) for name in step.writes):
                left[0] -= 1
                other = AgentRecord(f"other-{left[0]}", "eng", "", state="finished").row()
                rig.store.redis.hset(agents, other["name"], json.dumps(other))
            commit(self, step)

        def claim_of(name: str) -> bool:
            return ":".join(records.parts_of(name)[1:]).startswith(claim)

        monkeypatch.setattr(records.Records, "commit", moved_first)
        answer = rig.hub().admit(SLUG, ask())
        assert left == [0]
        if moves == 1:
            assert [answer["name"]] == running_on(rig.store, "t1")
        else:
            assert answer == {hive_admission.HELD: admission.SWARM_BUSY}
            assert (rig.store.claimant(SLUG, "t1"), running_on(rig.store, "t1")) == (None, [])
            assert rig.rows["t1"]["state"] == "open"


def after_death(url: str, last: int) -> tuple[bool, str | None, list[str], bool]:
    """Whether a hub that dies at its write number last still ended its claim, and what it left: the holder of the
    claim, the agents that run the task and whether a launch check waits for the holder."""
    commit, done = records.Records.commit, [0]

    def dies(self: Any, step: records.Step) -> None:
        if step.writes:
            if done[0] == last:
                raise HubDied
            done[0] += 1
        commit(self, step)

    with swarm(url) as rig, pytest.MonkeyPatch.context() as patch:
        hub, ended = rig.hub(), True
        patch.setattr(records.Records, "commit", dies)
        try:
            hub.admit(SLUG, ask())
        except HubDied:
            ended = False
        patch.setattr(records.Records, "commit", commit)
        holder = rig.store.claimant(SLUG, "t1")
        checked = holder in launch_check.pending(rig.store, SLUG)
        return ended, holder, running_on(rig.store, "t1"), checked


@pytest.mark.feature("hub-claim-one-write")
def test_a_hub_that_dies_at_any_write_leaves_no_claim_without_its_execution(url: str) -> None:
    deaths: list[tuple[bool, str | None, list[str], bool]] = []
    while not deaths or not deaths[-1][0]:
        deaths.append(after_death(url, len(deaths)))
    torn = [
        (number, holder, agents, checked)
        for number, (_, holder, agents, checked) in enumerate(deaths)
        if agents != ([holder] if holder else []) or (holder and not checked)
    ]
    assert torn == []
    assert deaths[-1][1] is not None
