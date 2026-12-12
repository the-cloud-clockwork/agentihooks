import subprocess
import sys
from pathlib import Path

import pytest

from scripts.swarm import naming, resume, snapshot
from scripts.swarm.store import APP_SERVER_TRANSPORT, MASTER, AgentRecord, RedisStore, SwarmConfig
from scripts.swarm.tick import Placed, SpawnError
from tests.swarm.test_tick import FakeRuntime

ID = "0f8e6d4c-1111-2222-3333-444455556666"


@pytest.fixture
def store():
    import fakeredis

    return RedisStore(fakeredis.FakeRedis(decode_responses=True))


def agent(**changes):
    fields = {"name": "sw-eng-1", "lane": "eng", "task": "t1", "harness": "claude", "account": "a1"}
    return AgentRecord(**{**fields, "conversation_id": ID, **changes})


def always(*_):
    return True


@pytest.mark.parametrize(
    ("record", "worktree", "exists", "quota", "reason"),
    [
        (agent(), "/wt/sw-eng-1", always, always, ""),
        (agent(conversation_id=""), "/wt/sw-eng-1", always, always, "no conversation id"),
        (agent(), "", always, always, "no worktree"),
        (agent(), "/wt/sw-eng-1", lambda _: False, always, "worktree gone"),
        (agent(), "/wt/sw-eng-1", always, lambda *_: False, "account a1 out of quota"),
        (agent(), "/wt/sw-eng-1", always, lambda *_: None, ""),
        (agent(account=""), "/wt/sw-eng-1", always, lambda *_: False, ""),
    ],
)
def test_the_resume_decision_names_why_an_agent_cannot_reopen_its_conversation(record, worktree, exists, quota, reason):
    assert resume.blocker(record, worktree, exists, quota) == reason


def test_the_quota_check_asks_about_the_agents_own_harness_and_account():
    asked = []
    resume.blocker(agent(harness="codex", account="cx1"), "/wt", always, lambda *a: asked.append(a))
    assert asked == [("codex", "cx1")]


@pytest.mark.feature("operator-master-up-resume-master-login")
@pytest.mark.parametrize("accounts", [["slot-1", "slot-4"], ["slot-4"]])
@pytest.mark.parametrize("seat", ["master@sw", ""])
def test_a_front_door_master_checks_free_master_logins_instead_of_its_old_account(
    monkeypatch: pytest.MonkeyPatch, accounts: list[str], seat: str
) -> None:
    from scripts import master_claude_login, master_logins

    record = agent(lane=MASTER, task=MASTER, profile="master", seat=seat, account="slot-1")
    monkeypatch.setattr(master_claude_login, "free", lambda name: accounts if name == record.name else [])
    monkeypatch.setattr(master_logins, "usage", lambda account, now: (0.0, 100.0 if account == "slot-1" else 5.0, now))
    assert resume.blocker(record, "/wt", always, lambda *_: pytest.fail("the previous account is not the route")) == ""


@pytest.mark.feature("operator-master-up-resume-master-login")
@pytest.mark.parametrize("accounts", [[], ["drained"], ["primary"], ["drained", "primary"]])
def test_a_front_door_master_names_the_login_slots_when_none_has_room(
    monkeypatch: pytest.MonkeyPatch, accounts: list[str]
) -> None:
    from scripts import master_claude_login, master_logins
    from scripts.routing import reservation

    monkeypatch.setattr(master_claude_login, "free", lambda name: accounts)
    monkeypatch.setattr(master_logins, "usage", lambda account, now: (0.0, 98.0 if account == "drained" else 90.0, now))
    monkeypatch.setattr(master_logins, "week_left", lambda account, now: {"drained": 2.0, "primary": 10.0}[account])
    monkeypatch.setenv(reservation.PRIMARY_RESERVE_ENV, "10")
    monkeypatch.setattr(reservation, "primary_login", lambda: "primary")
    record = agent(lane=MASTER, task=MASTER, profile="master", seat="master@sw")
    assert resume.blocker(record, "/wt", always, lambda *_: True) == (
        "no free stored master login slot above its drain line and outside the primary reserve"
    )


@pytest.mark.feature("master-login-pick-agrees-with-handoff-week-line")
@pytest.mark.parametrize(("used", "blocked"), [(96.9, False), (97.0, True)])
def test_a_front_door_resume_counts_a_login_at_the_hooks_week_line_as_drained(
    monkeypatch: pytest.MonkeyPatch, used: float, blocked: bool
) -> None:
    from hooks import config as hooks_config
    from scripts import master_claude_login, master_logins
    from scripts.routing import reservation

    monkeypatch.setattr(hooks_config, "QUOTA_HANDOFF_WEEK_PCT", 97.0)
    monkeypatch.setattr(master_claude_login, "free", lambda name: ["second"])
    monkeypatch.setattr(master_logins, "usage", lambda account, now: (0.0, used, now))
    monkeypatch.setattr(master_logins, "week_left", lambda account, now: 100.0 - used)
    monkeypatch.setattr(reservation, "primary_login", lambda: "primary")
    record = agent(lane=MASTER, task=MASTER, profile="master", seat="master@sw")
    reason = resume.blocker(record, "/wt", always, lambda *_: True)
    assert reason == (
        "no free stored master login slot above its drain line and outside the primary reserve" if blocked else ""
    )


@pytest.mark.feature("operator-master-up-resume-master-login")
@pytest.mark.parametrize(
    ("lane", "harness", "profile", "seat"),
    [
        ("eng", "claude", "master", "master@sw"),
        (MASTER, "codex", "master", "master@sw"),
        (MASTER, "claude", "master", "master-2@sw"),
        (MASTER, "claude", "custom-master", "master@sw"),
    ],
)
def test_other_resume_routes_keep_the_recorded_account_quota_check(
    monkeypatch: pytest.MonkeyPatch, lane: str, harness: str, profile: str, seat: str
) -> None:
    from scripts import master_claude_login

    monkeypatch.setattr(master_claude_login, "free", lambda _: pytest.fail("this route does not use a master login"))
    record = agent(lane=lane, harness=harness, profile=profile, seat=seat)
    assert resume.blocker(record, "/wt", always, lambda *_: False) == "account a1 out of quota"


@pytest.mark.feature("operator-master-up-resume-master-login")
@pytest.mark.parametrize(("reset", "allowed"), [(50.0, True), (200.0, False)])
def test_a_master_login_is_available_again_after_its_week_reset(
    monkeypatch: pytest.MonkeyPatch, reset: float, allowed: bool
) -> None:
    import time

    from scripts import master_claude_login, master_logins

    monkeypatch.setattr(time, "time", lambda: 100.0)
    monkeypatch.setattr(master_claude_login, "free", lambda name: ["reset-slot"])
    monkeypatch.setattr(master_logins, "_readings", lambda account: [(90.0, 0.0, 200.0, 100.0, reset)])
    record = agent(lane=MASTER, task=MASTER, profile="master", seat="master@sw")
    reason = resume.blocker(record, "/wt", always, lambda *_: True)
    assert reason == (
        "" if allowed else "no free stored master login slot above its drain line and outside the primary reserve"
    )


class ResumingRuntime(FakeRuntime):
    def __init__(self, fail=None):
        super().__init__()
        self.resumed, self.resume_fail = [], fail

    def resume(self, config, agent, text):
        if self.resume_fail:
            raise SpawnError(self.resume_fail)
        self.resumed.append((agent.name, agent.conversation_id, text))
        self.live.add(agent.name)
        return Placed(
            pane_id="w2:p9",
            harness=agent.harness,
            account=agent.account,
            model="opus",
            effort="high",
            model_source="lane-default",
            model_confidence=0.5,
        )


def saved(store, tmp_path, conversation=ID, worktree=True, **fields):
    store.create(SwarmConfig("sw", str(tmp_path), 2, 1))
    store.put_agent("sw", agent(pane_id="w1:p1", conversation_id=conversation, seat="eng-1@sw", started_at=5, **fields))
    master = AgentRecord("sw-master-1", MASTER, MASTER, pane_id="w1:m1", harness="claude", seat="master@sw")
    store.put_agent("sw", master)
    store.claim("sw", "t1", "sw-eng-1", 600_000)
    (tmp_path / "wt").mkdir(exist_ok=True)
    listing = f"worktree {tmp_path / 'wt'}\nbranch refs/heads/sw-eng-1\n" if worktree else ""
    snapshot.take(store, "sw", 99, run=lambda argv, **kw: subprocess.CompletedProcess(argv, 0, listing, ""))
    store.redis.flushall()


def restore(store, runtime):
    return snapshot.restore(store, "sw", live=set(), runtime=runtime, has_quota=lambda *_: True, now_ms=1_000)


def test_restore_reopens_an_agent_in_its_own_conversation_and_forces_one_without_an_id_fresh(store, tmp_path):
    saved(store, tmp_path)
    rt = ResumingRuntime()
    outcomes = restore(store, rt)
    assert [(o.name, o.outcome, o.reason) for o in outcomes] == [
        ("sw-eng-1", "resumed", "own conversation reopened"),
        ("sw-master-1", "awaiting-decision", "no conversation id"),
    ]
    ((name, conversation, _),) = rt.resumed
    assert (name, conversation) == ("sw-eng-1", ID)
    eng = next(a for a in store.agents("sw") if a.name == "sw-eng-1")
    assert (eng.state, eng.pane_id, eng.seat, eng.task, eng.launched_at) == (
        "working",
        "w2:p9",
        "eng-1@sw",
        "t1",
        1_000,
    )
    assert store.claimant("sw", "t1") == "sw-eng-1"
    assert next(a for a in store.agents("sw") if a.lane == MASTER).state == "awaiting-decision"
    assert store.config("sw").state == "paused"


@pytest.mark.feature("swarm-resume-keeps-execution-identity")
def test_a_restored_execution_keeps_its_identity_and_start_and_records_the_resume_as_launch(
    store: RedisStore, tmp_path: Path
) -> None:
    store.create(SwarmConfig("sw", str(tmp_path), 2, 1))
    name = store.next_name("sw", "eng", 5)
    started = store.start_execution(
        "sw", agent(name=name, pane_id="w1:p1", seat="eng-1@sw", started_at=5, state="working"), ""
    )
    store.claim("sw", "t1", name, 600_000)
    (tmp_path / "wt").mkdir()
    listing = f"worktree {tmp_path / 'wt'}\nbranch refs/heads/{naming.plain(name)}\n"
    snapshot.take(store, "sw", 99, run=lambda argv, **kw: subprocess.CompletedProcess(argv, 0, listing, ""))
    store.redis.flushall()
    outcomes = restore(store, ResumingRuntime())
    assert [(o.name, o.outcome, o.reason) for o in outcomes] == [(name, "resumed", "own conversation reopened")]
    [eng] = store.agents("sw")
    assert (eng.execution_id, eng.generation, eng.started_at) == (started.execution_id, started.generation, 5)
    assert (eng.state, eng.pane_id, eng.launched_at) == ("working", "w2:p9", 1_000)


def test_a_resumed_agent_is_told_it_was_restored_and_must_reread_its_task_folder_and_the_ledger(store, tmp_path):
    saved(store, tmp_path)
    rt = ResumingRuntime()
    restore(store, rt)
    text = rt.resumed[0][2]
    assert "restored" in text
    assert "/.agentihooks/swarm/sw/tasks/t1" in text
    assert snapshot.ledger_source("sw") in text
    assert "Before acting, re-read" in text


@pytest.mark.feature("seat-brief")
@pytest.mark.parametrize("harness", ["claude", "codex"])
def test_a_resume_adds_one_brief_and_confirmation_without_repeating_the_handoff(
    store: RedisStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, harness: str
) -> None:
    from scripts.swarm import prompt

    action = "Read the saved task proof."
    handoff = f"# Handoff v2\n## Done\nresume-body-sentinel\n## Next\n1. {action}\n"
    saved(store, tmp_path, harness=harness)

    def read_handoff(slug: str, task: str) -> str:
        assert slug == "sw" and task in ("t1", "master")
        return handoff if task == "t1" else ""

    monkeypatch.setattr(store, "handoff", read_handoff)
    runtime = ResumingRuntime()
    restore(store, runtime)
    text = runtime.resumed[0][2]
    restored = resume.restored_text("sw", agent(seat="eng-1@sw"), snapshot.ledger_source("sw"))
    assert text.startswith(f"{restored}\n{prompt.SEAT_BRIEF}\n")
    assert text.count(prompt.SEAT_BRIEF) == 1
    assert "resume-body-sentinel" not in text
    assert "agentihooks swarm sw confirm-handoff " in text
    assert f"--next '1. {action}'" in text


@pytest.mark.feature("seat-brief")
@pytest.mark.parametrize(
    ("harness", "transport"),
    [("claude", ""), ("codex", ""), ("codex", APP_SERVER_TRANSPORT)],
    ids=["claude", "codex-legacy", "codex-push"],
)
def test_a_resumed_master_is_given_the_next_action_its_confirmation_accepts(
    store: RedisStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, harness: str, transport: str
) -> None:
    import shlex

    from scripts.handoff import transfers
    from scripts.swarm import prompt

    store.create(SwarmConfig("sw", str(tmp_path), 2, 1))
    master = AgentRecord(
        "sw-master-1",
        MASTER,
        MASTER,
        pane_id="w1:m1",
        harness=harness,
        transport=transport,
        seat="master@sw",
        conversation_id=ID,
    )
    store.put_agent("sw", master)
    snapshot.take(store, "sw", 99, run=lambda argv, **kw: subprocess.CompletedProcess(argv, 0, "", ""))
    store.redis.flushall()
    handoff = "# Handoff v2\n## Done\nmaster-body-sentinel\n## Next\n1. Rearm a Monitor on the ledger and answer the operator.\n"
    monkeypatch.setattr(store, "handoff", lambda slug, task: handoff if (slug, task) == ("sw", MASTER) else "")
    runtime = ResumingRuntime()
    restore(store, runtime)
    ((_, _, text),) = runtime.resumed
    assert text.count(prompt.SEAT_BRIEF) == 1
    assert "master-body-sentinel" not in text
    transfer, flag, action = shlex.split(text.split("confirm-handoff ", 1)[1].splitlines()[0])
    resumed = next(a for a in store.agents("sw") if a.name == master.name)
    transfers.confirm(store, "sw", transfer, resumed, action, 2_000)
    assert flag == "--next"
    assert transfers.get(store, "sw", transfer)["handoff"] == handoff
    assert transfers.get(store, "sw", transfer)["next"] == "1. Rearm a Monitor on the ledger and answer the operator."
    assert transfers.get(store, "sw", transfer)["continuity"] == {
        "state": "confirmed",
        "at": 2_000,
        "by": master.name,
        "next": action,
    }


@pytest.mark.feature("seat-brief")
@pytest.mark.parametrize("harness", ["claude", "codex"])
def test_an_unseated_resume_retains_its_inline_handoff_without_a_seat_brief(
    store: RedisStore, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, harness: str
) -> None:
    import shlex

    from scripts.swarm import prompt

    store.create(SwarmConfig("sw", str(tmp_path), 2, 1))
    worker = agent(pane_id="w1:p1", harness=harness)
    store.put_agent("sw", worker)
    handoff = "# Handoff v2\n## Done\nunseated-body-sentinel\n## Next\n1. Read the saved task proof.\n"

    def read_handoff(slug: str, task: str) -> str:
        assert (slug, task) == ("sw", "t1")
        return handoff

    monkeypatch.setattr(store, "handoff", read_handoff)
    runtime = ResumingRuntime()
    ledger = snapshot.ledger_source("sw")
    outcomes = resume.reopen(store, "sw", {worker.name: str(tmp_path)}, runtime, 1_000, ledger, has_quota=always)
    assert outcomes[0].outcome == resume.RESUMED
    ((_, _, text),) = runtime.resumed
    assert text.startswith(
        f"{resume.restored_text('sw', worker, ledger)}\nRead this handoff before continuing. Confirm you read it and "
        "will take its first Next action by running agentihooks swarm sw confirm-handoff "
    )
    assert prompt.SEAT_BRIEF not in text
    assert handoff in text
    transfer, flag, action = shlex.split(text.split("confirm-handoff ", 1)[1].splitlines()[0])
    assert transfer == outcomes[0].transfer
    assert flag == "--next"
    assert action == "1. Read the saved task proof."


@pytest.mark.feature("seat-brief")
@pytest.mark.parametrize("module", ["scripts.swarm.resume", "scripts.swarm.snapshot", "scripts.swarm.prompt"])
def test_resume_entry_modules_import_in_a_fresh_interpreter(module: str) -> None:
    result = subprocess.run(
        [sys.executable, "-c", f"import {module}"],
        cwd=Path(__file__).parents[2],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr


def test_a_resumed_agent_record_takes_the_model_effort_and_source_its_relaunch_reports(store, tmp_path):
    saved(store, tmp_path, model="sonnet", effort="low", model_source="luna", model_confidence=0.99)
    restore(store, ResumingRuntime())
    eng = next(a for a in store.agents("sw") if a.name == "sw-eng-1")
    assert (eng.model, eng.effort, eng.model_source, eng.model_confidence) == ("opus", "high", "lane-default", 0.5)


def test_a_resume_that_fails_to_start_leaves_the_agent_to_start_fresh_with_the_reason(store, tmp_path):
    saved(store, tmp_path)
    outcomes = restore(store, ResumingRuntime(fail="herdr never reported the conversation"))
    assert (outcomes[0].outcome, outcomes[0].reason) == (
        "awaiting-decision",
        "resume failed to start: herdr never reported the conversation",
    )
    assert {a.state for a in store.agents("sw")} == {"awaiting-decision"}


def test_restore_asks_the_quota_check_it_is_given(store, tmp_path):
    saved(store, tmp_path, account="acct-x")
    outcomes = snapshot.restore(store, "sw", live=set(), runtime=ResumingRuntime(), has_quota=lambda *_: False)
    assert outcomes[0].reason == "account acct-x out of quota"


def test_a_gone_worktree_forces_fresh_without_trying_to_resume(store, tmp_path):
    saved(store, tmp_path, worktree=False)
    rt = ResumingRuntime()
    outcomes = restore(store, rt)
    assert (outcomes[0].outcome, outcomes[0].reason) == ("awaiting-decision", "no worktree")
    assert rt.resumed == []


def test_the_outcomes_are_kept_on_the_swarm(store, tmp_path):
    saved(store, tmp_path)
    restore(store, ResumingRuntime())
    assert [(r["name"], r["outcome"], r["reason"], r["task"]) for r in store.restored("sw")] == [
        ("sw-eng-1", "resumed", "own conversation reopened", "t1"),
        ("sw-master-1", "awaiting-decision", "no conversation id", MASTER),
    ]
