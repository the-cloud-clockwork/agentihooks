from types import SimpleNamespace
from typing import Any, cast

import pytest

from scripts.events import memory
from scripts.events.bus import Bus
from scripts.events.config import BusConfig
from scripts.events.envelope import Envelope
from scripts.hive import auth
from scripts.hub import registry, wait_ends
from scripts.inbox.store import InboxStore
from scripts.swarm import idle, waits
from scripts.swarm.ledger_events import PullRequest
from scripts.swarm.store import AgentRecord, RedisStore

ME = "engineer@a1b2c3-0001"
URL = "https://github.com/o/r/pull/7"
OTHER = "https://github.com/o/r/pull/8"
GREEN = PullRequest("OPEN", None, 1, False, True, head="first")
CHECKS = {"kind": "checks", "target": URL, "head": "first"}
MERGE = {"kind": "merge", "target": URL}


def _ended(outcome: str) -> str:
    return (
        f"Your wait on {outcome} has ended. Pick task t1 back up: agentihooks swarm sw done, block, "
        "or wait on the next thing."
    )


def _event(kind: str = "checks.completed", url: str = URL) -> Envelope:
    return Envelope("e1", kind, "sw", "pull", url, 1, 5_000, "github", {"url": url})


@pytest.fixture
def rig(monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    import fakeredis

    monkeypatch.setattr(waits, "required_green", lambda target, head: True)
    store = RedisStore(fakeredis.FakeRedis(decode_responses=True))
    store.put_agent("sw", AgentRecord(name=ME, lane="eng", task="t1", seat="eng-1@sw"))
    store.put_agent("sw", AgentRecord(name="engineer@a1b2c3-0002", lane="eng", task="t2", seat="eng-2@sw"))
    pulls = {URL: GREEN}
    reads: list[str] = []

    def github(url: str) -> PullRequest | None:
        reads.append(url)
        return pulls.get(url)

    ledger = SimpleNamespace(
        task=lambda slug, task_id: {"id": task_id, "pr_url": URL} if (slug, task_id) == ("sw", "t1") else None
    )
    react = wait_ends.WaitEnds(store, ledger, github, clock=lambda: 5_000)

    def hold(held: dict) -> None:
        idle.declare_wait(store.redis, "sw", ME, 10_000_000, "", 1, on=held)

    def told() -> list[str]:
        return [item.text for item in InboxStore(store.redis).inbox("eng-1@sw")]

    return SimpleNamespace(
        store=store, pulls=pulls, reads=reads, github=github, ledger=ledger, react=react, hold=hold, told=told
    )


@pytest.mark.parametrize(
    "held, kind, pull, outcome",
    [
        (CHECKS, "checks.completed", GREEN, f"checks on {URL}, now green"),
        (MERGE, "pull.merged", PullRequest("MERGED", 2, 1, False, True), f"pull request {URL}, now merged"),
        (
            {**MERGE, "queued": True},
            "merge.dequeued",
            GREEN,
            f"pull request {URL}, now green; dropped from the merge queue; queue it again",
        ),
    ],
    ids=["checks-completed", "pull-merged", "merge-dequeued"],
)
@pytest.mark.feature("wait-ends-on-pull-event")
def test_a_pull_event_ends_a_matching_wait_with_one_item_and_the_polled_records(
    rig: SimpleNamespace, held: dict, kind: str, pull: PullRequest, outcome: str
) -> None:
    rig.hold(held)
    rig.pulls[URL] = pull
    rig.react.handle(_event(kind))
    assert rig.told() == [_ended(outcome)]
    assert idle.wait(rig.store.redis, "sw", ME) is None
    assert idle.woke(rig.store.redis, "sw", ME) == idle.waited(rig.store.redis, "sw", ME) == 5_000
    assert idle.wait_history(rig.store.redis, "sw", ME) == [{"until": 5_000, "reason": "", "at": 1, "on": held}]


@pytest.mark.parametrize(
    "held, url, state",
    [
        (CHECKS, OTHER, "working"),
        ({"kind": "intent", "target": URL, "task": "t1"}, URL, "working"),
        (CHECKS, URL, "finished"),
    ],
    ids=["another-pull-request", "another-wait-kind", "finished-agent"],
)
@pytest.mark.feature("wait-ends-on-pull-event")
def test_an_event_leaves_a_wait_it_does_not_name_open_and_reads_nothing(
    rig: SimpleNamespace, held: dict, url: str, state: str
) -> None:
    rig.store.put_agent("sw", AgentRecord(name=ME, lane="eng", task="t1", seat="eng-1@sw", state=state))
    rig.hold(held)
    rig.react.handle(_event(url=url))
    assert idle.wait(rig.store.redis, "sw", ME) == {"until": 10_000_000, "reason": "", "at": 1, "on": held}
    assert rig.told() == []
    assert rig.reads == []


@pytest.mark.feature("wait-ends-on-pull-event")
def test_an_event_whose_fresh_resolution_is_pending_leaves_the_wait_open(rig: SimpleNamespace) -> None:
    rig.hold(CHECKS)
    rig.pulls[URL] = PullRequest("OPEN", None, 1, False, False, head="first")
    rig.react.handle(_event())
    assert idle.wait(rig.store.redis, "sw", ME) == {"until": 10_000_000, "reason": "", "at": 1, "on": CHECKS}
    assert rig.told() == []


@pytest.mark.feature("wait-ends-on-pull-event")
def test_a_duplicate_event_sends_no_second_item(rig: SimpleNamespace) -> None:
    rig.hold(CHECKS)
    rig.react.handle(_event())
    rig.react.handle(_event())
    assert rig.told() == [_ended(f"checks on {URL}, now green")]


@pytest.mark.feature("wait-ends-on-pull-event")
def test_a_merge_wait_on_an_open_dependency_pull_request_holds_on_its_event(rig: SimpleNamespace) -> None:
    held = {"kind": "merge", "target": OTHER}
    rig.hold(held)
    rig.pulls[OTHER] = PullRequest("OPEN", None, 1, True, True, failed=("unit",))
    late = wait_ends.WaitEnds(rig.store, rig.ledger, rig.github, clock=lambda: waits.FRESH_MS + 5_000)
    late.handle(_event("merge.dequeued", OTHER))
    assert idle.wait(rig.store.redis, "sw", ME) == {"until": 10_000_000, "reason": "", "at": 1, "on": held}
    assert rig.told() == []


@pytest.mark.feature("wait-ends-on-pull-event")
def test_a_raising_wait_does_not_stop_the_other_waits_on_the_event(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    other = "engineer@a1b2c3-0002"
    rig.hold(CHECKS)
    idle.declare_wait(rig.store.redis, "sw", other, 10_000_000, "", 1, on=CHECKS)
    real = waits.end_one

    def end_one(store: Any, slug: str, agent: AgentRecord, held: dict, reads: waits.Reads, now_ms: int) -> str:
        if agent.name == ME:
            raise RuntimeError("boom")
        return real(store, slug, agent, held, reads, now_ms)

    monkeypatch.setattr(waits, "end_one", end_one)
    rig.react.handle(_event())
    assert [item.text for item in InboxStore(rig.store.redis).inbox("eng-2@sw")] == [
        _ended(f"checks on {URL}, now green").replace("task t1", "task t2")
    ]
    assert idle.wait(rig.store.redis, "sw", ME) == {"until": 10_000_000, "reason": "", "at": 1, "on": CHECKS}
    assert f"wait of {ME} failed: boom" in capsys.readouterr().err


@pytest.mark.feature("wait-ends-on-pull-event")
def test_the_hub_registry_wires_one_singleton_wait_end_reactor_per_pull_subject() -> None:
    bus = cast(Bus, memory.open_bus(BusConfig()))

    def clock() -> int:
        return 7_000

    found = {
        reactor.subject: reactor
        for reactor in registry.configured(bus, clock=clock)
        if reactor.name.startswith("wait-ends-")
    }
    assert sorted(found) == [
        "swarm.*.checks.completed",
        "swarm.*.merge.dequeued",
        "swarm.*.pull.closed",
        "swarm.*.pull.merged",
    ]
    assert all(reactor.singleton for reactor in found.values())
    owners = [cast(Any, reactor.handler).__self__ for reactor in found.values()]
    assert [(owner.clock, owner.ledger.service) for owner in owners] == [(clock, True)] * 4
    bus.close()


@pytest.mark.feature("hub-wait-ends-own-loop")
def test_the_hub_registry_serves_every_wait_end_reactor_on_its_own_loop() -> None:
    bus = cast(Bus, memory.open_bus(BusConfig()))
    assert registry.configured(bus).own_loop == {*wait_ends.SUBJECTS, "task-wait-ends", "reply-wait-ends"}
    bus.close()


RUN = "https://github.com/o/r/actions/runs/123"


def _suite(suite: str = "9", repository: str = "https://github.com/o/r", at: int = 5_000) -> Envelope:
    data: dict[str, object] = {"repository": repository, "suite": suite, "head": "a1", "conclusion": "success"}
    return Envelope("s1", "checks.completed", "sw", "suite", suite, 5_000, at, "github", data)


@pytest.fixture
def run(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """The Actions run GitHub holds, behind the real run cache."""
    state: dict[str, Any] = {"run": {"status": "in_progress", "conclusion": None, "check_suite_id": 9}, "reads": 0}

    def api(endpoint: str, caller: str) -> dict[str, Any]:
        state["reads"] += 1
        assert state["reads"] < 20, "the wait never moves past its finished runs"
        return dict(state["run"])

    monkeypatch.setattr(waits.run_wait, "_api", api)
    return state


@pytest.mark.feature("run-wait-ends-on-suite-event")
def test_a_finished_suite_ends_the_wait_on_its_run_past_the_cached_running_read(
    rig: SimpleNamespace, run: dict[str, Any]
) -> None:
    rig.hold({"kind": "checks", "target": RUN})
    rig.react.handle(_suite())
    assert run["reads"] == 0
    reads = waits.Reads({"t1": {"id": "t1"}}, InboxStore(rig.store.redis), rig.github, rig.github)
    held = cast(dict[str, Any], idle.wait(rig.store.redis, "sw", ME))
    [me] = [agent for agent in rig.store.agents("sw") if agent.name == ME]
    assert waits.end_one(rig.store, "sw", me, held, reads, 4_000) == ""
    assert cast(dict[str, Any], idle.wait(rig.store.redis, "sw", ME))["on"]["suite"] == "9"
    run["run"] = {"status": "completed", "conclusion": "success", "check_suite_id": 9}
    rig.react.handle(_suite())
    assert idle.wait(rig.store.redis, "sw", ME) is None
    assert rig.told() == [_ended(f"checks on {RUN}, now green")]


@pytest.mark.feature("run-wait-ends-on-suite-event")
@pytest.mark.parametrize(
    "event", [_suite(suite="10"), _suite(repository="https://github.com/o/other")], ids=["suite", "repository"]
)
def test_a_suite_of_another_run_reads_nothing_and_leaves_the_wait(
    rig: SimpleNamespace, run: dict[str, Any], event: Envelope
) -> None:
    rig.hold({"kind": "checks", "target": RUN, "suite": "9"})
    rig.react.handle(event)
    assert run["reads"] == 0
    assert idle.wait(rig.store.redis, "sw", ME) is not None


@pytest.mark.feature("run-wait-ends-on-suite-event")
def test_a_run_github_still_reports_going_asks_for_the_event_again_only_while_it_is_fresh(
    rig: SimpleNamespace, run: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    rig.hold({"kind": "checks", "target": RUN, "suite": "9"})
    rig.react.clock = lambda: 5_000 + wait_ends.SUITE_RETRY_MS
    with pytest.raises(wait_ends.RunPending) as pending:
        rig.react.handle(_suite(at=5_001))
    assert str(pending.value) == f"{RUN} still reads as running after its check suite completed"
    rig.react.handle(_suite(at=5_000))
    line = "hub: finished suite 9: 1 waits held, 0 ended, 120.0 s old"
    assert [out for out in capsys.readouterr().err.splitlines() if out.startswith("hub: finished")] == [line, line]
    assert idle.wait(rig.store.redis, "sw", ME) is not None
    assert rig.told() == []


@pytest.mark.feature("run-wait-ends-on-suite-event")
def test_every_finished_suite_leaves_one_hub_line_with_its_waits_and_age(
    rig: SimpleNamespace, run: dict[str, Any], capsys: pytest.CaptureFixture[str]
) -> None:
    rig.hold({"kind": "checks", "target": RUN, "suite": "9"})
    rig.react.clock = lambda: 7_500
    rig.react.handle(_suite(suite="10"))
    run["run"] = {"status": "completed", "conclusion": "success", "check_suite_id": 9}
    rig.react.handle(_suite())
    assert [line for line in capsys.readouterr().err.splitlines() if line.startswith("hub: finished suite")] == [
        "hub: finished suite 10: 0 waits held, 0 ended, 2.5 s old",
        "hub: finished suite 9: 1 waits held, 1 ended, 2.5 s old",
    ]


@pytest.mark.feature("run-wait-ends-on-suite-event")
def test_a_finished_suite_reads_the_task_of_each_holder_in_the_swarm_of_the_event(
    rig: SimpleNamespace, run: dict[str, Any]
) -> None:
    asked: list[tuple[str, str]] = []
    rig.ledger.task = lambda slug, task_id: asked.append((slug, task_id))
    rig.hold({"kind": "checks", "target": RUN, "suite": "9"})
    rig.react.clock = lambda: 5_000 + wait_ends.SUITE_RETRY_MS
    rig.react.handle(_suite())
    assert asked == [("sw", "t1")]


@pytest.fixture
def member_reads(monkeypatch: pytest.MonkeyPatch) -> list[object]:
    """One entry per read of the hive member records."""
    asked: list[object] = []

    def members(client: object) -> dict[str, dict[str, object]]:
        asked.append(client)
        return {"m1": {"name": "one"}}

    monkeypatch.setattr(auth, "members", members)
    return asked


@pytest.mark.feature("hub-wait-ends-read-members-once")
@pytest.mark.parametrize("suite", ["9", "10"], ids=["ends-a-wait", "matches-no-wait"])
def test_a_suite_event_reads_the_hive_members_once_for_every_agent(
    rig: SimpleNamespace, run: dict[str, Any], member_reads: list[object], suite: str
) -> None:
    rig.hold({"kind": "checks", "target": RUN, "suite": "9"})
    run["run"] = {"status": "completed", "conclusion": "success", "check_suite_id": 9}
    member_reads.clear()
    rig.react.handle(_suite(suite=suite))
    assert len(member_reads) == 1
    rig.react.handle(_suite(suite=suite))
    assert len(member_reads) == 2


@pytest.mark.feature("hub-wait-ends-read-members-once")
def test_a_closed_task_event_reads_the_hive_members_once_for_every_agent(
    rig: SimpleNamespace, member_reads: list[object]
) -> None:
    rig.react.task_changed(
        Envelope("t1-done", "task.changed", "sw", "task", "t1", 1, 5_000, "ledger", {"id": "t1", "state": "done"})
    )
    assert len(member_reads) == 1


@pytest.mark.feature("hub-wait-ends-read-members-once")
def test_a_reply_event_reads_the_hive_members_once_for_every_agent(
    rig: SimpleNamespace, member_reads: list[object]
) -> None:
    inbox = InboxStore(rig.store.redis)
    asked = inbox.send(ME, "helper", "which branch?")
    answer = inbox.reply(asked.id, "helper", "the dev branch")
    member_reads.clear()
    rig.react.replied(Envelope("w1", "inbox.wake", "sw", "inbox-wake", answer.id, 1, 5_000, "swarm", {"address": ME}))
    assert len(member_reads) == 1


@pytest.mark.feature("hub-wait-ends-read-waits-once")
def test_an_event_reads_the_waits_and_hosts_of_every_agent_in_one_call_each(
    rig: SimpleNamespace, run: dict[str, Any], member_reads: list[object], monkeypatch: pytest.MonkeyPatch
) -> None:
    for number in range(3, 9):
        name = f"engineer@a1b2c3-000{number}"
        seat = f"eng-{number}@sw"
        rig.store.put_agent("sw", AgentRecord(name=name, lane="eng", task=f"t{number}", seat=seat))
    rig.hold({"kind": "checks", "target": RUN, "suite": "9"})
    client = rig.store.redis
    send = client.execute_command
    asked: list[tuple[str, str]] = []

    def execute(command: str, key: Any = "", *rest: Any, **options: Any) -> Any:
        asked.append((command, str(key)))
        return send(command, key, *rest, **options)

    monkeypatch.setattr(client, "execute_command", execute)
    rig.react.handle(_suite(suite="10"))
    assert [command for command, key in asked if ":wait:" in key] == ["MGET"]
    assert [command for command, key in asked if key == rig.store.key("sw", "hosts")] == ["HMGET"]


@pytest.mark.feature("run-wait-several-runs")
def test_the_suite_of_the_last_running_run_ends_a_wait_on_several_past_every_cached_read(
    rig: SimpleNamespace, run: dict[str, Any]
) -> None:
    second = RUN.replace("123", "456")
    assert waits.run_wait.run_resolution(second) == ""
    rig.hold({"kind": "checks", "target": RUN, "suite": "9", "next": [second]})
    run["run"] = {"status": "completed", "conclusion": "success", "check_suite_id": 9}
    rig.react.handle(_suite())
    assert idle.wait(rig.store.redis, "sw", ME) is None
    assert rig.told() == [_ended(f"checks on {RUN}, now green; checks on {second}, now green")]
