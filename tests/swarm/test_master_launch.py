import builtins
import json
import os
import time
from collections.abc import Callable
from typing import Any

import pytest

from scripts.handoff import transfers
from scripts.inbox.store import InboxStore
from scripts.swarm import affinity, capacity, launch_check, master_launch, master_start, runtime
from scripts.swarm import tick as tick_module
from scripts.swarm.store import MASTER, AgentRecord, RedisStore, SwarmConfig, SwarmError, Unreachable
from scripts.swarm.tick import Placed, SpawnError
from tests.swarm.test_capacity import account
from tests.swarm.test_cli import env, run  # noqa: F401
from tests.swarm.test_tick import FakeRuntime

LAUNCH_CHECKED = True
ENDED = 1_791_374_400_000


class ResumingRuntime(FakeRuntime):
    def __init__(self):
        super().__init__()
        self.resumed, self.resume_fail, self.placed, self.configs, self.recovered = [], "", None, [], []
        self.store, self.spawn_states = None, []

    def resume(self, config, agent, text):
        if self.resume_fail:
            raise SpawnError(self.resume_fail)
        self.configs.append(config.slug)
        self.resumed.append((agent.name, agent.harness, agent.conversation_id, agent.profile, text))
        self.live.add(agent.name)
        return self.placed or Placed(
            pane_id="w2:m9",
            harness=agent.harness,
            account=agent.account,
            model="opus",
            effort="high",
            profile_decision={"validation": {"pid": 99}},
        )

    def spawn(self, config, lane, name, task):
        self.configs.append(config.slug)
        if self.store is not None:
            self.spawn_states.append(next(a.state for a in self.store.agents(config.slug) if a.name == name))
        return super().spawn(config, lane, name, task)

    def recover(self, name):
        self.recovered.append(name)
        return super().recover(name)


@pytest.fixture
def up(env, monkeypatch, tmp_path):  # noqa: F811
    from scripts.swarm import cli

    store, ledger, _ = env
    rt = ResumingRuntime()
    monkeypatch.setattr(cli, "HerdrRuntime", lambda: rt)
    ledger.joined, ledger.services = [], []
    ledger.join = lambda slug, name, role: ledger.joined.append((slug, name, role))
    monkeypatch.setattr(cli, "LedgerClient", lambda service=False: ledger.services.append(service) or ledger)
    ledger.closed = lambda slug: False
    run("sw", "create", "--repo", str(tmp_path), "--max-eng-agents", "0", "--max-ci-agents", "0")
    return store, ledger, rt


@pytest.fixture(autouse=True)
def stored_master_login(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts import master_claude_login, master_logins

    monkeypatch.setattr(master_claude_login, "free", lambda name: ["slot-4"])
    monkeypatch.setattr(master_logins, "usage", lambda account, now: (0.0, 0.0, 0.0))


@pytest.mark.feature("operator-master-up-resume-master-login")
@pytest.mark.parametrize(("profile", "fallback"), [("master", "master"), ("", "master"), ("master", "custom-master")])
def test_a_quota_stopped_master_resumes_on_the_placed_master_login_account(
    up: tuple[RedisStore, object, ResumingRuntime], monkeypatch: pytest.MonkeyPatch, profile: str, fallback: str
) -> None:
    from scripts import agent_choice, master_claude_login, master_logins

    store, _, rt = up
    run("sw", "set", f"master-profile={fallback}")
    name = gone_master(store, account="slot-1", profile=profile)
    monkeypatch.setattr(agent_choice, "account_has_quota", lambda *args: False)
    monkeypatch.setattr(master_claude_login, "free", lambda held: ["slot-1", "slot-4"])
    monkeypatch.setattr(master_logins, "usage", lambda account, now: (0.0, 100.0 if account == "slot-1" else 5.0, now))
    monkeypatch.setattr(rt, "placed", Placed("w2:m4", "claude", "slot-4", "opus", "xhigh", profile="master"))

    result, _ = direct(store, rt, master_launch.LAST)

    assert (result.master, result.pane, result.seat, result.choice) == (name, "w2:m4", "master@sw", "last")
    [record] = masters(store)
    assert (record.account, record.conversation_id, record.seat) == ("slot-4", "conv-1", "master@sw")
    assert rt.resumed[0][:4] == (name, "claude", "conv-1", "master")


@pytest.mark.feature("operator-master-up-resume-master-login")
def test_a_master_with_a_custom_fallback_keeps_its_recorded_account_refusal(
    up: tuple[RedisStore, object, ResumingRuntime], monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts import agent_choice, master_claude_login

    store, _, rt = up
    run("sw", "set", "master-profile=custom-master")
    gone_master(store, account="slot-1", profile="")
    monkeypatch.setattr(agent_choice, "account_has_quota", lambda *args: False)
    monkeypatch.setattr(master_claude_login, "free", lambda _: pytest.fail("custom fallback does not use master login"))
    with pytest.raises(SwarmError) as refused:
        direct(store, rt, master_launch.LAST)
    assert str(refused.value) == (
        "the last master cannot be resumed: account slot-1 out of quota; run master up --new for a new master"
    )
    assert rt.resumed == []


def answers(monkeypatch, *replies):
    asked, queue = [], list(replies)

    def ask(question=""):
        asked.append(question)
        if not queue:
            raise EOFError
        return queue.pop(0)

    monkeypatch.setattr(builtins, "input", ask)
    return asked


def gone_master(
    store,
    conversation="conv-1",
    harness="claude",
    profile="master",
    ended=ENDED,
    seat="master@sw",
    task=MASTER,
    **fields,
):
    name = store.next_name("sw", MASTER, 10)
    record = AgentRecord(
        name,
        MASTER,
        task,
        pane_id="w1:m1",
        harness=harness,
        conversation_id=conversation,
        profile=profile,
        seat=seat,
        started_at=10,
        **fields,
    )
    store.put_agent("sw", record)
    store.drop_agent("sw", name, at=ended)
    return name


def masters(store):
    return [a for a in store.agents("sw") if a.lane == MASTER]


def printed(capsys):
    return json.loads(capsys.readouterr().out.strip().splitlines()[-1])


def counted(store, count):
    from scripts.swarm_v2 import masters as master_seats

    master_seats.MasterSeats(store.redis).set_count("sw", count)


def test_the_prompt_shows_the_last_master_and_asks_last_or_new(up, monkeypatch, capsys):
    store, _, rt = up
    name = gone_master(store, harness="codex")
    asked = answers(monkeypatch, "1")
    assert run("sw", "master", "up") == 0
    out = capsys.readouterr().out
    assert f"Last master: {name} on codex, last ran 2026-10-07 12:00 UTC" in out
    assert "1) bring back the last master" in out and "2) start a new master" in out
    assert asked == ["Choose 1 or 2: "]
    assert [r[0] for r in rt.resumed] == [name]


def test_an_unclear_answer_is_asked_again(up, monkeypatch):
    store, _, rt = up
    gone_master(store)
    asked = answers(monkeypatch, "maybe", "new")
    assert run("sw", "master", "up") == 0
    assert len(asked) == 2 and len(rt.masters) == 1 and rt.resumed == []


def test_a_third_try_still_counts(up, monkeypatch):
    _, _, rt = up
    asked = answers(monkeypatch, "maybe", "x", "2")
    assert run("sw", "master", "up") == 0
    assert len(asked) == 3 and len(rt.masters) == 1


def test_three_unclear_answers_start_nothing_and_name_the_flags(up, monkeypatch, capsys):
    store, _, rt = up
    asked = answers(monkeypatch, "maybe", "x", "y", "2")
    assert run("sw", "master", "up") == 1
    assert capsys.readouterr().err.strip() == "swarm: no clear answer after 3 tries; pass --last or --new"
    assert len(asked) == 3 and rt.masters == [] and masters(store) == []


def test_no_answer_on_standard_input_names_the_flags(up, monkeypatch, capsys):
    store, _, rt = up
    answers(monkeypatch)
    assert run("sw", "master", "up") == 1
    assert "pass --last or --new" in capsys.readouterr().err
    assert rt.masters == [] and masters(store) == []


def test_choice_last_reopens_the_last_masters_own_conversation_in_the_master_seat(up, monkeypatch, capsys):
    store, ledger, rt = up
    name = gone_master(
        store, harness="codex", conversation="conv-7", account="acct-2", profile_decision={"validation": {"pid": 1}}
    )
    answers(monkeypatch, "1")
    assert run("sw", "master", "up") == 0
    [(resumed, harness, conversation, profile, text)] = rt.resumed
    assert (resumed, harness, conversation, profile) == (name, "codex", "conv-7", "master")
    assert "master up" in text and "agentihooks ledger --slug sw get tasks/<id>" in text
    [record] = masters(store)
    assert (record.name, record.state, record.pane_id, record.seat) == (name, "working", "w2:m9", "master@sw")
    assert record.conversation_id == "conv-7" and record.account == "acct-2" and record.harness == "codex"
    assert record.profile == "master" and record.profile_decision == {"validation": {"pid": 99}}
    assert store.seats.occupant("master@sw").occupant == name
    assert ledger.joined == [("sw", name, "orchestrator")]
    assert printed(capsys) == {"master": name, "pane": "w2:m9", "seat": "master@sw", "choice": "last"}
    assert rt.masters == []


@pytest.mark.feature("operator-master-up-resume-keeps-seat")
@pytest.mark.parametrize(("flags", "replies"), [(("--last",), ()), ((), ("1",))])
def test_a_resumed_master_keeps_its_execution_and_seat_so_its_handoff_finds_it(
    up: tuple[RedisStore, object, ResumingRuntime],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    flags: tuple[str, ...],
    replies: tuple[str, ...],
) -> None:
    from argparse import Namespace

    from scripts.swarm import cli

    store, _, rt = up
    name = store.next_name("sw", MASTER, 5)
    started = store.start_execution(
        "sw",
        AgentRecord(
            name,
            MASTER,
            MASTER,
            pane_id="w1:m1",
            harness="claude",
            conversation_id="conv-3",
            seat="master@sw",
            started_at=5,
        ),
    )
    answers(monkeypatch, *replies)
    assert run("sw", "master", "up", *flags) == 0
    assert printed(capsys) == {"master": name, "pane": "w2:m9", "seat": "master@sw", "choice": "last"}
    [record] = masters(store)
    assert (record.name, record.pane_id, record.state) == (name, "w2:m9", "working")
    assert (record.execution_id, record.started_at) == (started.execution_id, 5)
    assert record.launched_at > ENDED
    assert store.seats.occupant("master@sw").occupant == name
    assert cli._me(store, Namespace(slug="sw", name=name)).name == name


def retired_execution(store: RedisStore, seat: str = "master@sw", task: str = MASTER) -> AgentRecord:
    """A master the swarm started as an execution and then retired, so only its history row and ended execution
    remain."""
    started = store.start_execution(
        "sw",
        AgentRecord(
            store.next_name("sw", MASTER, 5),
            MASTER,
            task,
            pane_id="w1:m1",
            harness="claude",
            conversation_id="conv-3",
            seat=seat,
            started_at=5,
        ),
    )
    store.drop_agent("sw", started.name, at=ENDED)
    return started


def handoff_identity(store: RedisStore, name: str) -> AgentRecord:
    """The agent swarm handoff resolves for the named session."""
    from argparse import Namespace

    from scripts.swarm import cli

    return cli._me(store, Namespace(slug="sw", name=name))


@pytest.mark.feature("operator-master-up-resume-retired-master")
@pytest.mark.parametrize(("flags", "replies"), [(("--last",), ()), ((), ("1",))])
def test_a_master_the_swarm_retired_resumes_into_its_own_execution(
    up: tuple[RedisStore, object, ResumingRuntime],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    flags: tuple[str, ...],
    replies: tuple[str, ...],
) -> None:
    store, _, rt = up
    started = retired_execution(store)
    asked = answers(monkeypatch, *replies)
    assert run("sw", "master", "up", *flags) == 0
    assert printed(capsys) == {"master": started.name, "pane": "w2:m9", "seat": "master@sw", "choice": "last"}
    assert asked == [master_launch.CHOOSE] * len(replies)
    [record] = masters(store)
    assert (record.execution_id, record.generation, record.started_at, record.state) == (
        started.execution_id,
        started.generation,
        5,
        "working",
    )
    assert store.seats.occupant("master@sw").occupant == started.name
    assert handoff_identity(store, started.name) == record
    assert (rt.closed, rt.masters) == ([], [])


@pytest.mark.feature("operator-master-up-resume-second-seat")
def test_a_second_seat_master_resumes_in_its_own_seat_not_the_front_door(
    up: tuple[RedisStore, object, ResumingRuntime],
    capsys: pytest.CaptureFixture[str],
) -> None:
    store, _, rt = up
    counted(store, 2)
    started = retired_execution(store, seat="master-2@sw", task="master-2")
    assert run("sw", "master", "up", "--last") == 0
    assert printed(capsys) == {"master": started.name, "pane": "w2:m9", "seat": "master-2@sw", "choice": "last"}
    [record] = masters(store)
    assert (record.execution_id, record.generation, record.seat, record.task) == (
        started.execution_id,
        started.generation,
        "master-2@sw",
        "master-2",
    )
    assert store.seats.occupant("master-2@sw").occupant == started.name
    assert not store.seats.occupant("master@sw").occupant
    assert handoff_identity(store, started.name) == record
    assert (rt.closed, rt.masters) == ([], [])


@pytest.mark.feature("operator-master-up-resume-retired-master")
def test_a_history_row_whose_execution_is_gone_stays_the_last_master_as_recorded(
    up: tuple[RedisStore, object, ResumingRuntime],
) -> None:
    store, _, _ = up
    name = store.next_name("sw", MASTER, 5)
    row = {"name": name, "lane": MASTER, "task": MASTER, "seat": "master@sw", "started_at": 5, "ended_at": ENDED}
    store.redis.rpush(store.key("sw", "history"), json.dumps({**row, "execution_id": "exe-gone", "harness": "codex"}))
    assert master_launch.last_master(store, "sw") == AgentRecord(
        name, MASTER, MASTER, seat="master@sw", started_at=5, execution_id="exe-gone", harness="codex"
    )


@pytest.mark.feature("operator-master-up-history-scan")
def test_the_previous_lookup_reads_each_retired_masters_execution_by_id_not_the_full_scan(
    up: tuple[RedisStore, object, ResumingRuntime],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts.swarm import execution as execution_module

    store, _, _ = up
    for index in range(40):
        retired_execution(store, seat=f"master-decoy-{index}@sw")
    known = retired_execution(store, seat="master-known@sw")
    known_row = json.loads(store.redis.lrange(store.key("sw", "history"), -1, -1)[0])
    unknown_row = {
        "name": store.next_name("sw", MASTER, 5),
        "lane": MASTER,
        "task": MASTER,
        "seat": "master-unknown@sw",
        "started_at": 5,
        "ended_at": ENDED,
        "execution_id": "exe-does-not-exist",
        "harness": "codex",
    }
    store.redis.rpush(store.key("sw", "history"), json.dumps(unknown_row))

    def refused(self: object, slug: str) -> list[AgentRecord]:
        raise AssertionError("the full executions read must not run")

    monkeypatch.setattr(execution_module.ExecutionRegistry, "records", refused)

    assert master_launch._ended(store, "sw", known_row) == store.execution_or_none("sw", known.execution_id)
    unknown_agent = AgentRecord(**{k: v for k, v in unknown_row.items() if k in master_launch.RECORD_FIELDS})
    conflicts_before = store.execution_identity_conflicts_total("sw")
    assert master_launch._ended(store, "sw", unknown_row) == unknown_agent
    assert store.execution_identity_conflicts_total("sw") == conflicts_before
    mismatched_row = {**known_row, "seat": "master-other@sw"}
    mismatched_agent = AgentRecord(**{k: v for k, v in mismatched_row.items() if k in master_launch.RECORD_FIELDS})
    assert master_launch._ended(store, "sw", mismatched_row) == mismatched_agent

    assert master_launch.last_master(store, "sw") is not None


def registered_master(store: RedisStore) -> str:
    """A master still on the registry whose pane is gone."""
    name = store.next_name("sw", MASTER, 10)
    store.put_agent(
        "sw",
        AgentRecord(
            name, MASTER, MASTER, pane_id="w1:m1", harness="claude", conversation_id="conv-1", seat="master@sw"
        ),
    )
    return name


@pytest.mark.feature("operator-master-up-resume-retires-failed-pane")
@pytest.mark.parametrize("earlier", [gone_master, registered_master])
def test_a_record_write_refused_after_the_pane_resumed_retires_that_pane_before_a_new_master(
    up: tuple[RedisStore, object, ResumingRuntime],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    earlier: Callable[[RedisStore], str],
) -> None:
    store, _, rt = up
    old = earlier(store)

    def refused(self: RedisStore, slug: str, agent: AgentRecord) -> None:
        raise SwarmError("stale or changed execution identity")

    monkeypatch.setattr(RedisStore, "revive_agent", refused)
    asked = answers(monkeypatch, "1", "y")
    assert run("sw", "master", "up") == 0
    assert asked == [master_launch.CHOOSE, master_launch.OFFER]
    launched = printed(capsys)
    assert (launched["choice"], launched["seat"]) == ("new", "master@sw")
    assert launched["master"] != old
    assert "w2:m9" in rt.closed
    assert old not in rt.live
    assert store.seats.exit_of(old) == {
        "seat": "master@sw",
        "reason": "its resumed record was refused",
        "generation": 1,
    }
    assert store.seats.occupant("master@sw").occupant == launched["master"]
    assert [a.name for a in masters(store)] == [launched["master"]]
    assert handoff_identity(store, launched["master"]).seat == "master@sw"


@pytest.mark.feature("tick-master-start-keeps-opened-session")
@pytest.mark.parametrize("earlier", [gone_master, registered_master])
def test_a_resumed_master_that_will_not_end_keeps_its_seat_and_no_new_master_starts(
    up: tuple[RedisStore, Any, Any],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    earlier: Callable[[RedisStore], str],
) -> None:
    store, _, rt = up
    old = earlier(store)
    rt.stuck.add(old)

    def refused(self: RedisStore, slug: str, agent: AgentRecord) -> None:
        raise SwarmError("the message store timed out")

    monkeypatch.setattr(RedisStore, "revive_agent", refused)
    answers(monkeypatch, "1", "y")
    assert run("sw", "master", "up") == 1
    assert f"the front door seat master@sw is held by the live {old}" in capsys.readouterr().err
    assert (rt.masters, old in rt.live) == ([], True)
    assert store.seats.occupant("master@sw").occupant == old
    assert not store.seats.left(old, "master@sw")
    tick_module._recover_master("sw", store.config("sw"), store, rt, AT)
    assert [a.name for a in masters(store)] == [old]


def test_choice_new_launches_a_fresh_master_reading_the_seat_handoff_recap_and_learned(up, monkeypatch, capsys):
    store, ledger, rt = up
    gone_master(store)
    store.put_handoff("sw", MASTER, "# Handoff v2\n## Next\nAnswer the operator.\n")
    store.memory.add_recap("master@sw", "old", MASTER, "recap text", 5)
    store.memory.learn("master@sw", "old", "lesson because reason", 6)
    answers(monkeypatch, "2")
    assert run("sw", "master", "up") == 0
    [(name, task)] = rt.masters
    assert task["id"] == MASTER and task["seat"] == "master@sw"
    assert "Answer the operator." in task["handoff"]
    assert [r["text"] for r in task["recaps"]] == ["recap text"]
    assert [n["text"] for n in task["learned"]] == ["lesson because reason"]
    [record] = masters(store)
    assert (record.name, record.state, record.pane_id) == (name, "working", "w1:m1")
    assert store.seats.occupant("master@sw").occupant == name
    assert store.handoff("sw", MASTER) == ""
    assert ledger.joined == [("sw", name, "orchestrator")]
    assert printed(capsys) == {"master": name, "pane": "w1:m1", "seat": "master@sw", "choice": "new"}
    assert rt.resumed == []


def test_flag_last_answers_without_a_prompt(up, monkeypatch):
    store, _, rt = up
    name = gone_master(store)
    asked = answers(monkeypatch)
    assert run("sw", "master", "up", "--last") == 0
    assert asked == [] and [r[0] for r in rt.resumed] == [name]


def test_flag_new_answers_without_a_prompt(up, monkeypatch):
    store, _, rt = up
    gone_master(store)
    asked = answers(monkeypatch)
    assert run("sw", "master", "up", "--new") == 0
    assert asked == [] and len(rt.masters) == 1 and rt.resumed == []


def test_last_and_new_flags_exclude_each_other(up):
    with pytest.raises(SystemExit):
        run("sw", "master", "up", "--last", "--new")


@pytest.mark.parametrize(
    ("fields", "reason"),
    [
        ({"conversation": ""}, "no conversation id"),
        ({"harness": ""}, "its harness is not recorded"),
    ],
)
def test_a_last_master_that_cannot_be_resumed_says_why_and_offers_a_new_one(up, monkeypatch, capsys, fields, reason):
    store, _, rt = up
    gone_master(store, **fields)
    asked = answers(monkeypatch, "1", "y")
    assert run("sw", "master", "up") == 0
    assert f"The last master cannot be resumed: {reason}" in capsys.readouterr().out
    assert asked[-1] == "Start a new master instead? [y/N] "
    assert rt.resumed == [] and len(rt.masters) == 1


def test_declining_the_new_master_starts_nothing_and_exits_non_zero(up, monkeypatch, capsys):
    store, _, rt = up
    gone_master(store, conversation="")
    answers(monkeypatch, "1", "n")
    assert run("sw", "master", "up") == 1
    assert "no master started" in capsys.readouterr().err
    assert rt.masters == [] and masters(store) == []


def test_no_recorded_master_cannot_be_brought_back(up, monkeypatch, capsys):
    store, _, rt = up
    answers(monkeypatch, "1", "y")
    assert run("sw", "master", "up") == 0
    out = capsys.readouterr().out
    assert "No earlier master is recorded for this swarm." in out
    assert "The last master cannot be resumed: no earlier master is recorded" in out
    assert len(rt.masters) == 1


def test_a_resume_that_does_not_start_says_why_and_offers_a_new_one(up, monkeypatch, capsys):
    store, _, rt = up
    name = gone_master(store)
    rt.resume_fail = "herdr never showed conversation conv-1"
    answers(monkeypatch, "1", "yes")
    assert run("sw", "master", "up") == 0
    assert "cannot be resumed: resume did not start: herdr never showed conversation conv-1" in capsys.readouterr().out
    assert [a.name for a in masters(store)] != [name] and len(rt.masters) == 1


def test_flag_last_that_cannot_resume_exits_non_zero_without_switching(up, monkeypatch, capsys):
    store, _, rt = up
    gone_master(store, conversation="")
    asked = answers(monkeypatch)
    assert run("sw", "master", "up", "--last") == 1
    err = capsys.readouterr().err
    assert "the last master cannot be resumed: no conversation id" in err and "--new" in err
    assert asked == [] and rt.masters == [] and masters(store) == []


def test_the_last_master_is_the_newest_one(up):
    store, _, _ = up
    gone_master(store, conversation="conv-old")
    newer = gone_master(store, conversation="conv-new", ended=ENDED + 1)
    assert master_launch.last_master(store, "sw").name == newer


def test_a_last_master_still_running_is_named_and_a_new_one_offered(up, monkeypatch, capsys):
    store, _, rt = up
    gone_master(store, conversation="conv-old")
    newer = gone_master(store, conversation="conv-new", ended=ENDED + 1)
    rt.live.add(newer)
    asked = answers(monkeypatch, "1", "y")
    assert run("sw", "master", "up") == 0
    out = capsys.readouterr().out
    assert f"Last master: {newer} on claude" in out
    assert "The last master cannot be resumed: it is still running" in out
    assert asked[-1] == master_launch.OFFER and rt.resumed == [] and len(rt.masters) == 1


def test_flag_last_with_the_last_master_still_running_exits_non_zero(up, monkeypatch, capsys):
    store, _, rt = up
    name = gone_master(store)
    rt.live.add(name)
    answers(monkeypatch)
    assert run("sw", "master", "up", "--last") == 1
    assert "the last master cannot be resumed: it is still running" in capsys.readouterr().err
    assert rt.resumed == [] and rt.masters == []


def test_a_last_master_is_never_resumed_onto_a_live_front_door_and_the_new_one_takes_its_own_seat(
    up, monkeypatch, capsys
):
    store, _, rt = up
    front = AgentRecord("master@a1b2c3-0005", MASTER, MASTER, harness="claude", seat="master@sw", started_at=5)
    store.put_agent("sw", front)
    rt.live.add(front.name)
    gone_master(store, conversation="conv-new")
    counted(store, 2)
    asked = answers(monkeypatch, "1", "y")
    assert run("sw", "master", "up") == 0
    out = capsys.readouterr().out
    assert "The last master cannot be resumed: the front door master master@a1b2c3-0005 is live" in out
    assert asked[-1] == master_launch.OFFER and rt.resumed == []
    assert json.loads(out.strip().splitlines()[-1])["seat"] == "master-2@sw"


def test_last_and_replace_flags_exclude_each_other(up):
    with pytest.raises(SystemExit):
        run("sw", "master", "up", "--last", "--replace")


def test_a_dead_master_still_in_the_registry_is_the_last_master(up):
    store, _, _ = up
    gone_master(store)
    record = AgentRecord(
        "master@a1b2c3-0009", MASTER, MASTER, harness="claude", conversation_id="c9", started_at=ENDED + 5
    )
    store.put_agent("sw", record)
    assert master_launch.last_master(store, "sw").name == "master@a1b2c3-0009"


def test_a_master_launched_later_is_the_last_master_even_when_an_older_one_ended_after_its_launch(up):
    store, _, _ = up
    gone_master(store, ended=ENDED + 10)
    record = AgentRecord(
        "master@a1b2c3-0009", MASTER, MASTER, harness="claude", conversation_id="c9", started_at=ENDED + 5
    )
    store.put_agent("sw", record)
    assert master_launch.last_master(store, "sw").name == "master@a1b2c3-0009"


@pytest.mark.feature("operator-master-up-resume-keeps-seat")
def test_a_master_resumed_after_a_later_master_ended_is_the_last_master(
    up: tuple[RedisStore, object, ResumingRuntime],
) -> None:
    store, _, _ = up
    gone_master(store)
    record = AgentRecord(
        "master@a1b2c3-0009",
        MASTER,
        MASTER,
        harness="claude",
        conversation_id="c9",
        started_at=5,
        launched_at=ENDED + 20,
    )
    store.put_agent("sw", record)
    last = master_launch.last_master(store, "sw")
    assert last is not None and last.name == "master@a1b2c3-0009"


def test_a_new_master_records_its_launch_on_its_own_record_not_a_stale_seat_execution(up, monkeypatch):
    store, _, rt = up
    stale = AgentRecord(store.next_name("sw", MASTER, 5), MASTER, MASTER, seat="master@sw", started_at=5)
    store.start_execution("sw", stale)
    answers(monkeypatch)
    assert run("sw", "master", "up", "--new") == 0
    [(name, _)] = rt.masters
    found = {a.name: a for a in masters(store)}
    assert (found[name].pane_id, found[name].state) == ("w1:m1", "working")
    assert found[stale.name].pane_id == ""


def test_a_new_master_beside_a_live_front_door_takes_its_own_seat_and_title(up, monkeypatch, capsys):
    from scripts.swarm_v2 import masters as master_seats

    store, _, rt = up
    live = AgentRecord("master@a1b2c3-0005", MASTER, MASTER, harness="claude", seat="master@sw", started_at=5)
    store.put_agent("sw", live)
    rt.live.add(live.name)
    counted(store, 2)
    answers(monkeypatch)
    assert run("sw", "master", "up", "--new") == 0
    launched = printed(capsys)
    seats = {a.name: a.seat for a in masters(store) if a.state != "finished"}
    assert seats == {live.name: "master@sw", launched["master"]: "master-2@sw"}
    assert (launched["seat"], launched["pane"]) == ("master-2@sw", "w1:m1")
    assert rt.killed == []
    [(_, task)] = rt.masters
    assert (task["id"], task["seat"], task["masters"]) == ("master-2", "master-2@sw", 2)
    titles = {master_seats.title("sw", seat) for seat in seats.values()}
    assert titles == {"master 1 · sw", "master 2 · sw"}


def test_a_new_master_skips_every_master_seat_already_held(up, monkeypatch, capsys):
    store, _, rt = up
    for name, seat in (("master@a1b2c3-0005", "master@sw"), ("master@a1b2c3-0006", "master-2@sw")):
        store.put_agent("sw", AgentRecord(name, MASTER, MASTER, harness="claude", seat=seat, started_at=5))
        rt.live.add(name)
    counted(store, 3)
    answers(monkeypatch)
    assert run("sw", "master", "up", "--new") == 0
    assert printed(capsys)["seat"] == "master-3@sw"


def test_a_new_master_beside_a_live_front_door_reads_its_own_seat_handoff_and_launch(up, monkeypatch, capsys):
    from scripts.swarm_v2 import masters as master_seats

    store, _, rt = up
    live = AgentRecord("master@a1b2c3-0005", MASTER, MASTER, harness="claude", seat="master@sw", started_at=5)
    store.put_agent("sw", live)
    rt.live.add(live.name)
    gone = AgentRecord("master@a1b2c3-0006", MASTER, MASTER, state="finished", seat="master-2@sw", started_at=5)
    store.put_agent("sw", gone)
    rt.live.add(gone.name)
    master_seats.MasterSeats(store.redis).set_count("sw", 4)
    store.put_handoff("sw", "master-3", "seat three handoff")
    store.redis.hset(store.key("sw", "launch-assignments"), "master-3", json.dumps({"profile": "", "harness": ""}))
    answers(monkeypatch)
    assert run("sw", "master", "up", "--new") == 0
    launched = printed(capsys)
    assert (launched["seat"], launched["choice"]) == ("master-3@sw", "new")
    [(_, task)] = rt.masters
    assert (task["handoff"], task["masters"]) == ("seat three handoff", 4)
    assert task["launch_assignment"]["profile"] == "master"
    assert store.handoff("sw", "master-3") == ""
    assert store.redis.hget(store.key("sw", "launch-assignments"), "master-3") is None


@pytest.mark.feature("backend-master-transfer")
def test_a_new_master_beside_a_live_front_door_confirms_the_handoff_left_in_its_seat(
    up: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    store, _, rt = up
    live = AgentRecord("master@a1b2c3-0005", MASTER, MASTER, harness="claude", seat="master@sw", started_at=5)
    store.put_agent("sw", live)
    rt.live.add(live.name)
    counted(store, 2)
    gone = [AgentRecord("master@a1b2c3-0004", MASTER, task, seat=f"{task}@sw") for task in (MASTER, "master-2")]
    left = [transfers.record(store, "sw", agent, "recycle", "## Next\n- Go on.\n", 5) for agent in gone]
    answers(monkeypatch)
    assert run("sw", "master", "up", "--new") == 0
    launched = printed(capsys)
    [(_, task)] = rt.masters
    occupant = next(agent for agent in store.agents("sw") if agent.name == launched["master"])
    confirmed = transfers.confirm(store, "sw", left[1]["id"], occupant, "Go on.", 9)
    assert task["transfer"]["id"] == left[1]["id"]
    assert (confirmed["successor"], confirmed["continuity"]["state"]) == (occupant.name, "confirmed")
    assert transfers.get(store, "sw", left[0]["id"]) == left[0]


def test_a_finished_front_door_still_running_keeps_its_seat(up, monkeypatch, capsys):
    store, _, rt = up
    live = AgentRecord("master@a1b2c3-0005", MASTER, MASTER, state="finished", seat="master@sw", started_at=5)
    store.put_agent("sw", live)
    rt.live.add(live.name)
    counted(store, 2)
    answers(monkeypatch)
    assert run("sw", "master", "up", "--new") == 0
    assert printed(capsys)["seat"] == "master-2@sw"


@pytest.mark.feature("operator-dead-starting-front-door")
def test_a_starting_front_door_in_a_one_seat_pool_gets_no_second_master(
    up: tuple[RedisStore, object, ResumingRuntime], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    store, _, rt = up
    front = AgentRecord("master@a1b2c3-0005", MASTER, MASTER, state="starting", seat="master@sw", started_at=5)
    store.put_agent("sw", front)
    rt.live.add(front.name)
    answers(monkeypatch)
    assert run("sw", "master", "up", "--new") == 1
    assert (
        "the front door master master@a1b2c3-0005 is starting and every master seat is held (master seat count 1)"
        in capsys.readouterr().err
    )
    assert rt.masters == [] and [a.name for a in masters(store)] == [front.name]


@pytest.mark.feature("operator-dead-starting-front-door")
def test_a_dead_starting_front_door_is_finished_and_replaced(
    up: tuple[RedisStore, object, ResumingRuntime], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    store, _, rt = up
    front = AgentRecord("master@a1b2c3-0005", MASTER, MASTER, state="starting", seat="master@sw", started_at=5)
    store.put_agent("sw", front)
    answers(monkeypatch)
    assert run("sw", "master", "up", "--new") == 0
    assert printed(capsys)["seat"] == "master@sw"
    assert next(a for a in store.agents("sw") if a.name == front.name).state == "finished"
    assert len(rt.masters) == 1
    assert {a.seat for a in masters(store) if a.state != "finished"} == {"master@sw"}


def test_a_live_front_door_in_a_one_seat_pool_gets_no_second_master(up, monkeypatch, capsys):
    store, _, rt = up
    front = AgentRecord("master@a1b2c3-0005", MASTER, MASTER, state="working", seat="master@sw", started_at=5)
    store.put_agent("sw", front)
    rt.live.add(front.name)
    answers(monkeypatch)
    assert run("sw", "master", "up", "--new") == 1
    assert (
        "the front door master master@a1b2c3-0005 is working and every master seat is held (master seat count 1)"
        in capsys.readouterr().err
    )
    assert rt.masters == [] and [a.name for a in masters(store)] == [front.name]


def test_a_starting_front_door_with_a_free_counted_seat_gets_its_master_in_that_seat(
    up: tuple[RedisStore, object, ResumingRuntime], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.swarm_v2 import masters as master_seats

    store, _, rt = up
    front = AgentRecord("master@a1b2c3-0005", MASTER, MASTER, state="starting", seat="master@sw", started_at=5)
    store.put_agent("sw", front)
    rt.live.add(front.name)
    master_seats.MasterSeats(store.redis).set_count("sw", 2)
    answers(monkeypatch)
    assert run("sw", "master", "up", "--new") == 0
    assert printed(capsys)["seat"] == "master-2@sw"
    assert {a.seat for a in masters(store) if a.state != "finished"} == {"master@sw", "master-2@sw"}


def test_a_finished_master_still_running_holds_its_counted_seat_beside_a_starting_front_door(up, monkeypatch, capsys):
    from scripts.swarm_v2 import masters as master_seats

    store, _, rt = up
    front = AgentRecord("master@a1b2c3-0005", MASTER, MASTER, state="suspect", seat="master@sw", started_at=5)
    held = AgentRecord("master@a1b2c3-0006", MASTER, "master-2", state="finished", seat="master-2@sw", started_at=5)
    for record in (front, held):
        store.put_agent("sw", record)
    rt.live.add(held.name)
    master_seats.MasterSeats(store.redis).set_count("sw", 2)
    answers(monkeypatch)
    assert run("sw", "master", "up", "--new") == 1
    assert (
        "master@a1b2c3-0005 is suspect and every master seat is held (master seat count 2)" in capsys.readouterr().err
    )
    assert rt.masters == []


def test_a_failed_launch_beside_the_front_door_says_why_and_leaves_no_record(up, monkeypatch, capsys):
    store, _, rt = up
    live = AgentRecord("master@a1b2c3-0005", MASTER, MASTER, harness="claude", seat="master@sw", started_at=5)
    store.put_agent("sw", live)
    rt.live.add(live.name)
    counted(store, 2)
    rt.fail = True
    answers(monkeypatch)
    assert run("sw", "master", "up", "--new") == 1
    assert "the new master could not start: herdr down" in capsys.readouterr().err
    assert [a.name for a in masters(store)] == [live.name]


def test_a_replacing_master_retires_the_live_front_door_first(up, monkeypatch, capsys):
    store, _, rt = up
    live = AgentRecord("master@a1b2c3-0005", MASTER, MASTER, harness="claude", seat="master@sw", started_at=5)
    store.put_agent("sw", live)
    rt.live.add(live.name)
    answers(monkeypatch)
    assert run("sw", "master", "up", "--replace") == 0
    launched = printed(capsys)
    assert rt.killed == [live.name]
    held = [a for a in masters(store) if a.state != "finished" and a.name in rt.live]
    assert [(a.name, a.seat) for a in held] == [(launched["master"], "master@sw")]


@pytest.mark.feature("forced-master-start")
def test_a_forced_master_replaces_the_live_front_door_and_launches_forced(
    up: tuple[RedisStore, object, ResumingRuntime], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    store, _, rt = up
    live = AgentRecord("master@a1b2c3-0005", MASTER, MASTER, harness="claude", seat="master@sw", started_at=5)
    store.put_agent("sw", live)
    rt.live.add(live.name)
    answers(monkeypatch)
    assert run("sw", "master", "up", "--forced") == 0
    launched = printed(capsys)
    assert (rt.killed, launched["choice"]) == ([live.name], "forced")
    assert [(name, task.get("forced")) for name, task in rt.masters] == [(launched["master"], True)]


@pytest.mark.feature("forced-master-start")
@pytest.mark.parametrize(("flags", "replies"), [(["--replace"], ()), (["--new"], ()), ([], ("1", "y"))])
def test_a_replacing_new_or_offered_master_launches_unforced(
    up: tuple[RedisStore, object, ResumingRuntime],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    flags: list[str],
    replies: tuple[str, ...],
) -> None:
    store, _, rt = up
    gone_master(store, conversation="")
    answers(monkeypatch, *replies)
    assert run("sw", "master", "up", *flags) == 0
    assert printed(capsys)["choice"] == "new"
    assert ["forced" in task for _, task in rt.masters] == [False]


@pytest.mark.feature("forced-master-start")
def test_forced_and_last_flags_exclude_each_other(up: tuple[RedisStore, object, ResumingRuntime]) -> None:
    with pytest.raises(SystemExit):
        run("sw", "master", "up", "--last", "--forced")


def test_a_front_door_that_will_not_retire_starts_no_replacement(up, monkeypatch, capsys):
    store, _, rt = up
    live = AgentRecord("master@a1b2c3-0005", MASTER, MASTER, harness="claude", seat="master@sw", started_at=5)
    store.put_agent("sw", live)
    rt.live.add(live.name)
    rt.stuck.add(live.name)
    answers(monkeypatch)
    assert run("sw", "master", "up", "--replace") == 1
    assert "could not retire master@a1b2c3-0005; try again" in capsys.readouterr().err
    assert rt.masters == [] and [a.name for a in masters(store)] == [live.name]


def test_an_empty_saved_assignment_launches_from_the_swarm_config(up: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    store, _, rt = up
    store.redis.hset(store.key("sw", "launch-assignments"), MASTER, json.dumps({"profile": "", "harness": ""}))
    store.put_handoff("sw", MASTER, "# Handoff v2\n## Next\nGo on.\n")
    answers(monkeypatch)
    monkeypatch.setattr(master_launch.agent_choice, "choose", lambda requested, environ: ("claude", "rotation"))
    assert run("sw", "master", "up", "--new") == 0
    [(_, task)] = rt.masters
    launch = {"profile": "master", "harness": "claude", "model": "fable", "effort": "xhigh"}
    assert {k: task["launch_assignment"][k] for k in launch} == launch
    assert {k: task["handoff_envelope"]["launch"][k] for k in launch} == launch
    assert runtime.profile_choice.transfer(task)["harness"] == "claude"


def test_an_incomplete_saved_assignment_keeps_what_it_has_and_fills_the_rest(
    up: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    store, _, rt = up
    run("sw", "set", "master-agent=codex", "effort-max=medium")
    saved = {"profile": "master", "harness": "", "model": "", "effort": "", "account": "acct-3"}
    store.redis.hset(store.key("sw", "launch-assignments"), MASTER, json.dumps(saved))
    answers(monkeypatch)
    assert run("sw", "master", "up", "--new") == 0
    [(_, task)] = rt.masters
    assert task["launch_assignment"] == {
        "profile": "master",
        "harness": "codex",
        "model": "gpt-6.1-sol",
        "effort": "xhigh",
        "account": "acct-3",
    }


def test_no_saved_assignment_leaves_the_launch_to_the_profile_choice(up, monkeypatch):
    store, _, rt = up
    answers(monkeypatch)
    assert run("sw", "master", "up", "--new") == 0
    [(_, task)] = rt.masters
    assert "launch_assignment" not in task and not (task.get("handoff_envelope") or {}).get("launch")


@pytest.mark.feature("master-launch-swarm-model")
@pytest.mark.parametrize("path", ["master-up", "tick"])
@pytest.mark.parametrize("harness,model", [("claude", "sonnet"), ("codex", "gpt-6-sol")])
def test_both_master_launch_paths_put_a_saved_launch_on_the_swarm_model_setting(up, monkeypatch, path, harness, model):
    from scripts.swarm import model_catalog
    from scripts.tick.steps import masters

    store, _, rt = up
    catalog = {"claude": [{"model": "sonnet"}], "codex": [{"model": "gpt-6-sol"}]}
    monkeypatch.setattr(model_catalog, "catalog", lambda *args: catalog)
    lanes = store.config("sw").lanes
    store.update("sw", codex_model="gpt-6-sol", lanes={**lanes, MASTER: {**lanes.get(MASTER, {}), "model": "sonnet"}})
    saved = {"profile": "master", "harness": harness, "model": "", "effort": ""}
    store.redis.hset(store.key("sw", "launch-assignments"), MASTER, json.dumps(saved))
    if path == "tick":
        masters._master("sw", store.config("sw"), store, rt, int(time.time() * 1000))
    else:
        answers(monkeypatch)
        assert run("sw", "master", "up", "--new") == 0
    [(_, task)] = rt.masters
    assert (task["launch_assignment"]["harness"], task["launch_assignment"]["model"]) == (harness, model)


def test_a_resumed_master_without_a_recorded_profile_takes_the_swarm_master_profile(up, monkeypatch):
    store, _, rt = up
    run("sw", "set", "master-profile=boss")
    gone_master(store, profile="")
    answers(monkeypatch)
    assert run("sw", "master", "up", "--last") == 0
    assert rt.resumed[0][3] == "boss"


def test_a_failed_launch_prints_the_reason_and_exits_non_zero(up, monkeypatch, capsys):
    store, ledger, rt = up
    rt.fail = True
    answers(monkeypatch)
    assert run("sw", "master", "up", "--new") == 1
    assert "the new master could not start: herdr down" in capsys.readouterr().err
    assert masters(store) == []
    assert ledger.joined == [("sw", "master@a1b2c3-0001", "orchestrator")]


def test_a_stopped_swarm_is_paused_so_the_tick_keeps_the_master(up, monkeypatch):
    store, _, _ = up
    store.update("sw", state="stopped")
    answers(monkeypatch)
    assert run("sw", "master", "up", "--new") == 0
    assert store.config("sw").state == "paused"


def test_a_new_master_that_has_not_reported_stays_starting_under_the_ticks_watch(up, monkeypatch):
    store, _, rt = up
    store.put_handoff("sw", MASTER, "# Handoff v2\n## Next\nGo on.\n")
    monkeypatch.setattr(rt, "reported", lambda agent: False)
    answers(monkeypatch)
    assert run("sw", "master", "up", "--new") == 0
    [record] = masters(store)
    assert record.state == "starting"
    assert master_start.read(store, "sw")["name"] == record.name
    assert "Go on." in store.handoff("sw", MASTER)


def test_a_new_master_that_reported_leaves_no_pending_start(up, monkeypatch):
    store, _, _ = up
    answers(monkeypatch)
    assert run("sw", "master", "up", "--new") == 0
    assert master_start.read(store, "sw") == {}


def test_a_failed_launch_keeps_the_ticks_pending_start(up, monkeypatch):
    store, _, rt = up
    earlier = {"name": "", "task": {"id": MASTER}, "attempt": 1, "retry": True, "at": 3}
    master_start.save(store, "sw", earlier)
    rt.fail = True
    answers(monkeypatch)
    assert run("sw", "master", "up", "--new") == 1
    assert master_start.read(store, "sw") == earlier


def test_a_failed_launch_leaves_no_pending_start_of_its_own(up, monkeypatch):
    store, _, rt = up
    rt.fail = True
    answers(monkeypatch)
    assert run("sw", "master", "up", "--new") == 1
    assert master_start.read(store, "sw") == {}


def _opens_then_raises(rt: ResumingRuntime, monkeypatch: pytest.MonkeyPatch) -> None:
    spawn = rt.spawn

    def opened(config: SwarmConfig, lane: str, name: str, task: dict[str, Any]) -> Placed:
        spawn(config, lane, name, task)
        raise Unreachable("the message store timed out")

    monkeypatch.setattr(rt, "spawn", opened)


def _cannot_say() -> set[str]:
    raise Unreachable("the message store timed out")


@pytest.mark.feature("master-start-keeps-opened-session")
def test_a_start_that_raises_after_its_session_opened_keeps_its_record_and_refuses_a_second(
    up: tuple[RedisStore, Any, ResumingRuntime], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    store, _, rt = up
    store.redis.hset(store.key("sw", "launch-assignments"), MASTER, json.dumps({"harness": "claude"}))
    _opens_then_raises(rt, monkeypatch)
    answers(monkeypatch)
    assert run("sw", "master", "up", "--new") == 1
    [record] = masters(store)
    assert (record.state, record.seat, {record.name}) == ("starting", "master@sw", rt.live)
    assert master_start.read(store, "sw")["name"] == record.name
    assert not store.redis.hexists(store.key("sw", "launch-assignments"), MASTER)
    refused = capsys.readouterr().err
    assert record.name in refused and "the message store timed out" in refused
    assert run("sw", "master", "up", "--new") == 1
    assert f"the front door master {record.name} is starting" in capsys.readouterr().err
    assert [name for name, _ in rt.masters] == [record.name]


@pytest.mark.feature("master-start-keeps-opened-session")
def test_a_master_kept_after_its_start_raised_is_finished_once_its_session_reports(
    up: tuple[RedisStore, Any, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    store, ledger, rt = up
    _opens_then_raises(rt, monkeypatch)
    with pytest.raises(SwarmError):
        direct(store, rt, master_launch.NEW)
    assert master_start.observe("sw", store.config("sw"), store, ledger, rt, AT + 1) == []
    assert [(a.name, a.state) for a in masters(store)] == [(rt.masters[0][0], "working")]
    assert master_start.read(store, "sw") == {}


@pytest.mark.feature("master-start-keeps-opened-session")
def test_a_failed_start_keeps_its_record_while_the_runtime_cannot_say_whether_the_session_lives(
    up: tuple[RedisStore, Any, ResumingRuntime], monkeypatch: pytest.MonkeyPatch
) -> None:
    store, _, rt = up

    def lost(*_: object) -> Placed:
        monkeypatch.setattr(rt, "live_names", _cannot_say)
        raise SpawnError("herdr down")

    monkeypatch.setattr(rt, "spawn", lost)
    with pytest.raises(SwarmError, match="herdr down"):
        direct(store, rt, master_launch.NEW)
    [record] = masters(store)
    assert (record.state, master_start.read(store, "sw")["name"]) == ("starting", record.name)


@pytest.mark.feature("master-start-keeps-opened-session")
def test_a_start_that_failed_before_its_spawn_leaves_no_record_even_when_the_runtime_cannot_say(
    up: tuple[RedisStore, Any, ResumingRuntime], monkeypatch: pytest.MonkeyPatch
) -> None:
    store, _, rt = up

    def refused(*_: object) -> None:
        monkeypatch.setattr(rt, "live_names", _cannot_say)
        raise SwarmError("no quota was read")

    monkeypatch.setattr(capacity, "feed_spent", refused)
    with pytest.raises(SwarmError, match="no quota was read"):
        direct(store, rt, master_launch.NEW)
    assert (masters(store), master_start.read(store, "sw"), rt.masters) == ([], {}, [])


def test_no_master_started_leaves_a_stopped_swarm_and_closed_ledger_untouched(up, monkeypatch):
    store, ledger, _ = up
    store.update("sw", state="stopped")
    ledger.closed = lambda slug: True
    ledger.reopened = []
    ledger.reopen = lambda slug, by: ledger.reopened.append(by)
    answers(monkeypatch, "1", "n")
    assert run("sw", "master", "up") == 1
    assert store.config("sw").state == "stopped" and ledger.reopened == []


def test_a_closed_ledger_is_reopened_by_the_master_that_came_up(up, monkeypatch, capsys):
    store, ledger, _ = up
    ledger.closed = lambda slug: True
    ledger.reopened = []
    ledger.reopen = lambda slug, by: ledger.reopened.append((slug, by))
    answers(monkeypatch)
    assert run("sw", "master", "up", "--new") == 0
    assert ledger.reopened == [("sw", printed(capsys)["master"])]


AT = 1_791_380_000_000


def direct(store, rt, choice, *replies):
    queue, said = list(replies), []

    def ask(question):
        if not queue:
            raise EOFError
        return queue.pop(0)

    return master_launch.up(store, "sw", rt, AT, choice, ask, said.append), said


def history_row(store, name, lane, ended):
    store.put_agent("sw", AgentRecord(name, lane, lane, harness="claude", conversation_id="c", started_at=1))
    store.drop_agent("sw", name, at=ended)


@pytest.fixture
def india(monkeypatch):
    monkeypatch.setenv("TZ", "Asia/Kolkata")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


def test_no_master_at_all_has_no_last_master(up):
    store, _, _ = up
    assert master_launch.last_master(store, "sw") is None


def test_every_history_row_is_read_for_the_last_master(up):
    store, _, _ = up
    history_row(store, "engineer@a1b2c3-0001", "eng", ENDED - 2)
    history_row(store, "engineer@a1b2c3-0002", "eng", ENDED - 1)
    name = gone_master(store)
    assert master_launch.last_master(store, "sw").name == name


def test_a_later_row_of_another_lane_is_never_the_last_master(up):
    store, _, _ = up
    name = gone_master(store)
    history_row(store, "engineer@a1b2c3-0001", "eng", ENDED + 5)
    assert master_launch.last_master(store, "sw").name == name


def test_describe_words_and_the_time_in_utc(india):
    assert master_launch.describe(None) == "No earlier master is recorded for this swarm."
    unknown = master_launch.Previous(AgentRecord("m", MASTER, MASTER), ENDED)
    assert master_launch.describe(unknown) == "Last master: m on an unknown harness, last ran 2026-10-07 12:00 UTC"


def test_the_refusals_read_exactly(up, monkeypatch, capsys):
    store, _, _ = up
    answers(monkeypatch)
    assert run("sw", "master", "up") == 1
    assert capsys.readouterr().err.strip() == "swarm: no answer on standard input; pass --last or --new"
    gone_master(store, conversation="")
    answers(monkeypatch, "1", "n")
    assert run("sw", "master", "up") == 1
    assert capsys.readouterr().err.strip() == "swarm: no master started"


def test_fill_takes_every_empty_key_from_a_bare_config(monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts import agent_choice

    monkeypatch.setattr(agent_choice, "choose", lambda requested, environ: ("claude", "rotation"))
    bare = SwarmConfig("sw", "/repo", 0, 0)
    assert master_launch.fill({}, bare) == {
        "profile": "master",
        "harness": "claude",
        "model": "fable",
        "effort": "xhigh",
    }


def test_fill_keeps_a_saved_harness_and_picks_its_frontier_model():
    config = SwarmConfig("sw", "/repo", 0, 0, lanes={MASTER: {"agent": "claude"}})
    assert master_launch.fill({"harness": "codex"}, config)["model"] == "gpt-6.1-sol"


def test_fill_leaves_a_saved_launch_on_an_unknown_harness_unclamped():
    saved = {"harness": "copilot", "model": "gpt-x", "effort": "max"}
    assert master_launch.fill(saved, SwarmConfig("sw", "/repo", 0, 0)) == {"profile": "master", **saved}


@pytest.mark.parametrize("bounds", [("medium", "xhigh"), ("low", "medium")])
@pytest.mark.parametrize("harness", ["claude", "codex"])
@pytest.mark.parametrize("saved", ["", "low", "medium"])
def test_fill_never_leaves_a_master_launch_below_xhigh_whatever_the_saved_launch_or_range_says(
    harness: str, bounds: tuple[str, str], saved: str
) -> None:
    config = SwarmConfig("sw", "/repo", 0, 0, effort_min=bounds[0], effort_max=bounds[1])
    assert master_launch.fill({"harness": harness, "effort": saved}, config)["effort"] == "xhigh"


@pytest.mark.parametrize("bounds,launched", [(("medium", "xhigh"), "xhigh"), (("medium", "max"), "xhigh")])
def test_fill_holds_a_saved_front_door_master_max_at_xhigh_whatever_the_swarm_range(bounds, launched):
    config = SwarmConfig("sw", "/repo", 0, 0, effort_min=bounds[0], effort_max=bounds[1])
    assert master_launch.fill({"harness": "claude", "effort": "max"}, config)["effort"] == launched


def test_a_master_saved_on_an_unknown_harness_is_refused_cleanly(tmp_path):
    config = SwarmConfig("sw", "/repo", 0, 0)
    launch = {"harness": "copilot", "model": "gpt-x", "effort": "max"}
    task = {"id": MASTER, "handoff": "continue", "handoff_envelope": {"reason": "recycle", "launch": launch}}
    engine = runtime.HerdrRuntime(home=tmp_path, run=lambda *a, **k: pytest.fail("an unknown harness launched"))
    with pytest.raises(SpawnError) as error:
        engine.spawn(config, MASTER, "master@a1b2c3-0001", master_launch._filled(task, config))
    assert (str(error.value), error.value.status) == ("unsupported handoff harness: copilot", "unsupported")


def test_a_partial_handoff_launch_keeps_its_values_and_the_envelope() -> None:
    config = SwarmConfig("sw", "/repo", 0, 0)
    task = {"id": MASTER, "handoff_envelope": {"reason": "recycle", "launch": {"harness": "codex", "account": "a9"}}}
    filled = master_launch._filled(task, config)
    assert filled["handoff_envelope"] == {
        "reason": "recycle",
        "launch": {"profile": "master", "harness": "codex", "model": "gpt-6.1-sol", "effort": "xhigh", "account": "a9"},
    }


def test_a_task_without_handoff_or_saved_launch_is_left_alone():
    task = {"id": MASTER, "handoff": "", "handoff_envelope": {"reason": "recycle"}}
    assert master_launch._filled(task, SwarmConfig("sw", "/repo", 0, 0)) == task


def test_a_resumed_master_without_launch_facts_keeps_its_own(up):
    store, _, rt = up
    store.update("sw", lanes={**store.config("sw").lanes, MASTER: {"profile": "boss"}})
    name = gone_master(
        store,
        harness="codex",
        profile="",
        account="acct-1",
        model="old-m",
        effort="low",
        idle_ticks=5,
        task="",
        seat="",
    )
    rt.placed = Placed(pane_id="w2:m4", harness="")
    launched, _ = direct(store, rt, master_launch.LAST)
    [record] = masters(store)
    assert (record.harness, record.account, record.model, record.effort, record.profile) == (
        "codex",
        "acct-1",
        "old-m",
        "low",
        "boss",
    )
    assert (record.started_at, record.launched_at, record.idle_ticks, record.task, record.seat) == (
        10,
        AT,
        0,
        MASTER,
        "master@sw",
    )
    assert store.seats.history("master@sw")[-1]["at"] == AT
    assert rt.configs == ["sw"]
    text = rt.resumed[0][4]
    assert f"agentihooks swarm sw master up as {name}" in text and master_launch.ledger_source("sw") in text
    assert launched == master_launch.Launched(name, "w2:m4", "master@sw", master_launch.LAST)


def test_a_resumed_master_takes_the_launch_facts_it_reports(up):
    store, _, rt = up
    gone_master(store, harness="codex", account="acct-1", model="old-m", effort="low")
    rt.placed = Placed("w2:m5", "claude", "acct-2", "opus-new", "medium", profile="master-v2")
    direct(store, rt, master_launch.LAST)
    [record] = masters(store)
    assert (record.harness, record.account, record.model, record.effort, record.profile) == (
        "claude",
        "acct-2",
        "opus-new",
        "medium",
        "master-v2",
    )


def test_a_new_master_is_named_seated_and_primed_at_launch_time(up):
    store, _, rt = up
    rt.store = store
    store.set_peer("sw", "peer-x")
    old = AgentRecord("master@a1b2c3-0099", MASTER, MASTER, seat="master@sw")
    pending = transfers.record(store, "sw", old, "recycle", "# Handoff v2\n## Next\nGo.\n", 5)
    store.redis.hset(store.key("sw", "launch-assignments"), MASTER, json.dumps({"profile": "master"}))
    launched, _ = direct(store, rt, master_launch.NEW)
    name = launched.master
    [(_, task)] = rt.masters
    assert store.names.entry(name)["spawned_at"] == AT
    assert store.seats.history("master@sw")[-1]["at"] == AT
    assert (task["peer"], task["transfer"]["id"], task["transfer"]["successor"]) == ("peer-x", pending["id"], name)
    assert rt.spawn_states == ["starting"] and rt.configs == ["sw"]
    assert masters(store)[0].started_at == AT
    assert store.redis.hget(store.key("sw", "launch-assignments"), MASTER) is None
    assert launch_check.pending(store, "sw") == {name: {"task": MASTER, "at": AT, "relaunch": True}}


def test_an_unreported_new_master_is_watched_from_launch_time(up, monkeypatch):
    store, _, rt = up
    monkeypatch.setattr(rt, "reported", lambda agent: False)
    launched, _ = direct(store, rt, master_launch.NEW)
    started = master_start.read(store, "sw")
    assert (started["name"], started["task"]["id"], started["at"]) == (launched.master, MASTER, AT)


def order_item(store):
    return InboxStore(store.redis).send("operator", "master@sw", "hand off to claude").id


def test_a_failed_new_master_marks_its_transfer_absent_and_the_affinity_order_failed(up):
    store, _, rt = up
    old = AgentRecord("master@a1b2c3-0099", MASTER, MASTER, seat="master@sw")
    pending = transfers.record(store, "sw", old, "recycle", "# Handoff v2\n## Next\nGo.\n", 5)
    order = {
        "to": "claude",
        "from": "codex",
        "master": old.name,
        "item": order_item(store),
        "at": 1,
        "state": "ordered",
    }
    store.redis.set(store.key("sw", "master-affinity"), json.dumps(order))
    rt.fail = True
    with pytest.raises(SwarmError):
        direct(store, rt, master_launch.NEW)
    assert transfers.get(store, "sw", pending["id"])["binding"]["state"] == "absent"
    found = affinity.pending(store, "sw")
    assert (found["state"], found["reason"]) == ("failed", "herdr down")


def test_a_new_master_on_the_ordered_harness_closes_the_affinity_order(up):
    store, _, rt = up
    order = {"to": "claude", "from": "codex", "master": "x", "item": order_item(store), "at": 1, "state": "ordered"}
    store.redis.set(store.key("sw", "master-affinity"), json.dumps(order))
    direct(store, rt, master_launch.NEW)
    assert affinity.pending(store, "sw") is None


def test_the_tick_recovers_a_live_master_by_its_name(up):
    store, _, rt = up
    name = store.next_name("sw", MASTER, 1)
    rt.live.add(name)
    tick_module._recover_master("sw", store.ensure_code("sw"), store, rt, AT)
    assert rt.recovered == [name]


@pytest.mark.feature("agent-record-older-copy-never-wins")
def test_a_recovered_master_is_listed_in_the_pane_it_was_found_in(up: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    store, _, rt = up
    name = store.next_name("sw", MASTER, 1)
    record = AgentRecord(name, MASTER, MASTER, seat="master@sw", started_at=1, pane_id="w1:p1", launched_at=500)
    held = store.start_execution("sw", record)
    store.redis.hdel(store.key("sw", "agents"), name)
    rt.live.add(name)
    monkeypatch.setattr(rt, "recover", lambda name: Placed("w9:p9", "claude"))

    tick_module._recover_master("sw", store.ensure_code("sw"), store, rt, AT)

    [listed] = store.agents("sw")
    assert (listed.execution_id, listed.pane_id) == (held.execution_id, "w9:p9")
    assert store.execution("sw", held.execution_id).pane_id == "w9:p9"


def test_an_unknown_swarm_is_recreated_from_its_snapshot_first(up, monkeypatch, tmp_path):
    from scripts.swarm import cli

    store, _, rt = up
    made = []

    def recreate(given, slug, live):
        made.append((given, slug, live))
        store.create(SwarmConfig(slug, str(tmp_path), 0, 0))

    monkeypatch.setattr(cli.snapshot, "recreate", recreate)
    answers(monkeypatch)
    assert run("gone", "master", "up", "--new") == 0
    assert made == [(store, "gone", set())] and rt.live


@pytest.mark.parametrize("state", ["stopped", "stopping"])
def test_a_stopped_or_stopping_swarm_is_paused_and_its_timer_ensured(up, monkeypatch, state):
    from scripts.swarm import cli

    store, ledger, _ = up
    ensured, asked = [], []
    ledger.services.clear()
    monkeypatch.setattr(cli.timer, "entry_point", lambda: "/installed/agentihooks")
    monkeypatch.setattr(cli.timer, "ensure", lambda binary: ensured.append(binary) or True)
    ledger.closed = lambda slug: asked.append(slug) or False
    store.update("sw", state=state)
    answers(monkeypatch)
    assert run("sw", "master", "up", "--new") == 0
    assert store.config("sw").state == "paused"
    assert ensured == ["/installed/agentihooks"] and asked == ["sw"]
    assert ledger.services == [True]


def test_the_master_command_needs_its_up_action():
    from scripts.swarm import cli

    parsed = cli.build_parser().parse_args(["sw", "master", "up"])
    assert (parsed.action, parsed.choice) == ("up", "")
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["sw", "master"])


def test_a_new_master_reads_quota_before_it_is_placed(up, monkeypatch):
    store, _, rt = up
    order = []

    def capture(config, agents, now):
        assert [a.lane for a in agents] == [MASTER]
        order.append(("quota", config.slug, now))

    monkeypatch.setattr(rt, "quota_capacity", capture, raising=False)
    monkeypatch.setattr(rt, "quota_spent", lambda counter: order.append(("spent", counter(AT))), raising=False)
    store.redis.zadd(tick_module.HOST_SPENDS, {"now": AT, "later": AT + 1})
    spawn = rt.spawn
    monkeypatch.setattr(rt, "spawn", lambda *args: order.append("spawn") or spawn(*args))
    direct(store, rt, master_launch.NEW)
    assert order == [("spent", 1), ("quota", "sw", AT / 1000), "spawn"]


def quota_master(monkeypatch, tmp_path, observed, store):
    monkeypatch.setattr(capacity, "accounts", lambda environ, now, refresh=True: observed)
    rt = runtime.HerdrRuntime(
        home=tmp_path / "home", choose=lambda requested, environ: (requested or "claude", "priority")
    )
    monkeypatch.setattr(
        runtime.profile_choice,
        "choose",
        lambda config, lane, task, environ, hosted=(): runtime.profile_choice.ProfileDecision(
            "master", "task", "explicit"
        ),
    )
    live = AgentRecord("master@a1b2c3-0005", MASTER, MASTER, harness="claude", seat="master@sw", started_at=5)
    store.put_agent("sw", live)
    counted(store, 2)
    monkeypatch.setattr(rt, "live_names", lambda: {live.name})
    monkeypatch.setattr(rt, "reported", lambda agent: True)
    routes = []

    def launch(cfg, lane, task, name, argv, **kwargs):
        route = argv[argv.index("--route") + 1] if "--route" in argv else ""
        routes.append(route)
        return runtime.Placed("pane", argv[argv.index("--agent") + 1], route)

    monkeypatch.setattr(rt, "_launch", launch)
    rt.quota_capacity(store.config("sw"), store.agents("sw"), AT / 1000)
    return rt, routes


def test_a_new_master_leaves_a_warned_account_or_refuses_naming_it(up, monkeypatch, tmp_path):
    store, _, _ = up
    rt, routes = quota_master(monkeypatch, tmp_path, [account("w", left=5), account("ok")], store)
    launched, _ = direct(store, rt, master_launch.NEW)
    assert routes == ["ok"]
    store.drop_agent("sw", launched.master)
    rt, routes = quota_master(monkeypatch, tmp_path, [account("w", left=5)], store)
    refusal = "no claude or codex account has placeable quota seats: claude w is at its week quota warning"
    with pytest.raises(SwarmError, match=f"^the new master could not start: {refusal}$"):
        direct(store, rt, master_launch.NEW)
    assert routes == []


def test_a_new_master_free_to_pick_its_harness_refuses_naming_every_warned_account(up, monkeypatch, tmp_path):
    store, _, _ = up
    rt, routes = quota_master(
        monkeypatch, tmp_path, [account("w", left=5), account("cw", harness="codex", left=5)], store
    )
    warned = "claude w is at its week quota warning; codex cw is at its week quota warning"
    with pytest.raises(
        SwarmError,
        match=f"^the new master could not start: no claude or codex account has placeable quota seats: {warned}$",
    ):
        direct(store, rt, master_launch.NEW)
    assert routes == []


@pytest.mark.parametrize(("token", "kept"), [("operator-token", False), (None, True)])
def test_master_up_on_the_ledger_host_writes_through_the_local_ledger(monkeypatch, token, kept):
    from types import SimpleNamespace

    from scripts.swarm import cli
    from scripts.swarm_ledger import hosted_probe, storage

    monkeypatch.setattr(storage, "default", lambda: SimpleNamespace(token={"s1": token}.get))
    environ = {hosted_probe.HOSTED_ENV: "https://hosted.example"}
    cli.on_ledger_host("s1", environ)
    assert (hosted_probe.HOSTED_ENV in environ) is kept


def test_master_up_without_a_hosted_address_leaves_the_environment_alone(monkeypatch):
    from types import SimpleNamespace

    from scripts.swarm import cli
    from scripts.swarm_ledger import hosted_probe, storage

    monkeypatch.setattr(storage, "default", lambda: SimpleNamespace(token={"s1": "operator-token"}.get))
    environ = {"OTHER": "kept"}
    cli.on_ledger_host("s1", environ)
    assert environ == {"OTHER": "kept"}
    monkeypatch.setenv(hosted_probe.HOSTED_ENV, "https://hosted.example")
    cli.on_ledger_host("s1")
    assert hosted_probe.HOSTED_ENV not in os.environ


def test_master_up_checks_the_ledger_host_for_its_own_swarm(monkeypatch):
    from argparse import Namespace
    from typing import cast

    from scripts.swarm import cli

    seen = []
    monkeypatch.setattr(cli, "on_ledger_host", seen.append)
    monkeypatch.setattr(cli, "HerdrRuntime", object)
    monkeypatch.setattr(cli, "routed", lambda **_: (_ for _ in ()).throw(RuntimeError("stop")))
    with pytest.raises(RuntimeError, match="stop"):
        cli.cmd_master(cast(RedisStore, None), Namespace(action="up", slug="s1"))
    assert seen == ["s1"]
