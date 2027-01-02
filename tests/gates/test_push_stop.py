import subprocess
import time
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any, NoReturn

import pytest

from scripts.gates import Call, Decision, Gate, Who, push_stop
from scripts.gates.progress import Progress, heads_pass
from scripts.gates.push_stop import (
    FLOOR_S,
    GATE_FAILED,
    GATE_LATE,
    GATE_SLOW,
    PANIC_HELD,
    PROGRESS,
    PUSH_LATE,
    RESERVE_S,
    TEMPLATE,
    PushStop,
    count,
    record_text,
)
from scripts.gates.verdicts import Verdicts
from scripts.inbox.store import InboxStore
from scripts.swarm.naming import plain
from scripts.swarm.store import RedisStore, SwarmError

SLUG, ME = "demo", "engineer@100001-0001"
BRANCH = "engineer-100001-0001"
WHO = Who(name=ME, swarm=SLUG, lane="eng", task="t1")
STOP = Call("")
NOW = 5_000_000
IDENTITY = ("-c", "user.name=t", "-c", "user.email=t@example.com")


def git(path, *args):
    done = subprocess.run(["git", "-C", str(path), *IDENTITY, *args], capture_output=True, text=True, check=True)
    return done.stdout.strip()


class FakeLedger:
    def __init__(self, task):
        self.task, self.events, self.comments = task, [], []

    def state(self, slug):
        return {"tasks": [self.task] if slug == SLUG else [], "_meta": {"events": self.events}}

    def comment(self, slug, task_id, text, by):
        self.comments.append((slug, task_id, text, by))


@pytest.fixture
def rig(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    from tests.store_double import StoreDouble

    monkeypatch.setenv("GIT_COMMITTER_DATE", f"@{NOW // 1000} +0000")
    origin, seed, root = tmp_path / "origin.git", tmp_path / "seed", tmp_path / "worktrees"
    git(tmp_path, "init", "--bare", "-b", "dev", str(origin))
    git(tmp_path, "clone", str(origin), str(seed))
    (seed / "readme").write_text("seed\n")
    git(seed, "add", "readme")
    git(seed, "commit", "-m", "seed")
    git(seed, "push", "origin", "HEAD:refs/heads/dev")
    tree = root / "repo" / BRANCH
    git(seed, "fetch", "origin")
    git(seed, "worktree", "add", "-b", BRANCH, str(tree), "origin/dev")
    git(seed, "remote", "set-url", "--push", "origin", str(origin))
    git(seed, "remote", "set-url", "origin", "https://github.com/o/r.git")
    store = RedisStore(StoreDouble())
    store.redis.hset(
        store.key(SLUG, "config"),
        mapping={"slug": SLUG, "repo": str(seed), "max_eng": 1, "max_ci": 0, "state": "running"},
    )
    ledger = FakeLedger({"id": "t1", "state": "claimed", "claimed_by": ME, "pr_url": "", "kind": "code"})
    ticks = []
    gate = PushStop(
        connect=lambda: store,
        ledger=lambda: ledger,
        root=root,
        now=lambda: NOW,
        clock=lambda: ticks.pop(0) if ticks else time.monotonic(),
        github=lambda url: None,
    )

    def stop(who=WHO, started=None):
        gate.started = time.monotonic() if started is None else started
        return gate.decide(STOP, who, Verdicts(SLUG, gate.name, tmp_path))

    def commit(name="work"):
        (tree / name).write_text(name)
        git(tree, "add", name)
        git(tree, "commit", "-m", name)
        return git(tree, "rev-parse", "HEAD")

    def remote_head():
        return git(tmp_path, "ls-remote", str(origin), f"refs/heads/{BRANCH}").split("\t")[0]

    def inbox():
        return [item.text for item in InboxStore(store.redis).inbox(ME) if not item.fyi]

    rig = type("Rig", (), {})()
    rig.store, rig.ledger, rig.gate, rig.tree, rig.origin, rig.root = store, ledger, gate, tree, origin, root
    rig.stop, rig.commit, rig.remote_head, rig.inbox, rig.seed = stop, commit, remote_head, inbox, seed
    rig.ticks = ticks
    return rig


def test_it_is_a_stop_gate_that_ships_enforcing():
    gate = PushStop()
    assert isinstance(gate, Gate)
    assert gate.name == "push-stop"
    assert gate.default_mode == "enforce"
    assert gate.matches(Call(""))
    assert not gate.matches(Call("Bash"))


def test_the_template_is_the_operator_text() -> None:
    assert TEMPLATE == (
        "You cannot leave uncommitted or unpushed changes. Commit them now. If the task is done, land it on "
        "dev as your opening prompt says. If not, update the task and record progress through the swarm API."
    )


@pytest.mark.feature("push-stop-old-copy")
def test_a_fresh_worktree_with_no_work_stops_freely(rig):
    decision = rig.stop()
    assert (decision.allowed, decision.reason) == (True, "")
    assert rig.remote_head() == ""
    assert rig.inbox() == []


def test_commits_ahead_of_origin_are_pushed_by_the_hook_and_recorded_on_the_task(rig):
    rig.ledger.task["pr_url"] = "https://github.com/o/r/pull/7"
    head = rig.commit()
    assert rig.stop().allowed
    assert rig.remote_head() == head
    assert git(rig.tree, "rev-parse", "--abbrev-ref", "@{upstream}") == f"origin/{BRANCH}"
    record = (
        f"The stop hook pushed the task branch https://github.com/o/r/tree/{BRANCH} with its head at "
        f"https://github.com/o/r/commit/{head}"
    )
    assert rig.ledger.comments == [("demo", "t1", record, "swarm")]
    mark = Progress(rig.store.redis, SLUG).read(ME)
    assert (mark.outcome, mark.outcome_at) == ("pushed", NOW)


@pytest.mark.feature("push-pause-passes-held-commit")
def test_the_agent_is_told_once_of_a_push_the_hook_made_and_when_its_next_may_go(rig: Any) -> None:
    head = rig.commit()
    assert not rig.stop().allowed
    rig.stop()

    [line] = [item for item in InboxStore(rig.store.redis).inbox(ME) if item.fyi]
    assert (line.sender, line.text) == (
        "swarm",
        f"The stop hook pushed commit {head[:10]} to {BRANCH}. The next new commit may be pushed from 01:28:20 UTC.",
    )
    assert not push_stop.is_notice(line)


def test_a_clean_pushed_worktree_stops_freely_and_pushes_nothing_again(rig):
    rig.ledger.task["pr_url"] = "https://github.com/o/r/pull/7"
    rig.commit()
    assert rig.stop().allowed
    rig.ledger.comments.clear()
    assert rig.stop().allowed
    assert rig.ledger.comments == []


def test_uncommitted_changes_refuse_the_stop_with_the_template_once_in_the_inbox(rig):
    rig.ledger.task["pr_url"] = "https://github.com/o/r/pull/7"
    (rig.tree / "readme").write_text("changed\n")
    decision = rig.stop()
    assert (decision.allowed, decision.reason) == (False, TEMPLATE)
    assert rig.stop().reason == TEMPLATE
    assert rig.inbox() == [TEMPLATE]


def test_an_untracked_file_counts_as_uncommitted(rig):
    rig.ledger.task["pr_url"] = "https://github.com/o/r/pull/7"
    (rig.tree / "new").write_text("new\n")
    assert rig.stop().reason == TEMPLATE


def test_dirty_work_still_pushes_the_commits_it_holds(rig):
    rig.ledger.task["pr_url"] = "https://github.com/o/r/pull/7"
    head = rig.commit()
    (rig.tree / "new").write_text("new\n")
    assert rig.stop().reason == TEMPLATE
    assert rig.remote_head() == head


@pytest.mark.feature("push-stop-old-copy")
def test_a_live_review_helper_of_the_session_holds_the_commit_demand_until_it_ends(monkeypatch, rig, tmp_path):
    from hooks import config, hook_manager

    for flag in ("CI_MANIFESTO_ENABLED", "BRAIN_ENABLED", "BRAIN_WRITER_ENABLED"):
        monkeypatch.setattr(config, flag, False)
    monkeypatch.setattr(config, "AGENTIHOOKS_HOME", tmp_path / "home")
    helper = {"session_id": "main", "agent_id": "reader", "agent_type": "code-reviewer"}

    def stop(session: str) -> Decision:
        rig.gate.started = time.monotonic()
        return rig.gate.decide(Call("", session=session), WHO, Verdicts(SLUG, rig.gate.name, tmp_path))

    rig.ledger.task["pr_url"] = "https://github.com/o/r/pull/7"
    head = rig.commit()
    (rig.tree / "readme").write_text("reviewed\n")
    hook_manager.on_subagent_start(helper)
    assert stop("main").allowed
    assert rig.remote_head() == head
    assert rig.inbox() == []
    assert stop("other").reason == TEMPLATE
    hook_manager.on_subagent_stop(helper)
    decision = stop("main")
    assert (decision.allowed, decision.reason) == (False, TEMPLATE)


def test_a_closed_template_item_is_sent_again(rig):
    rig.ledger.task["pr_url"] = "https://github.com/o/r/pull/7"
    (rig.tree / "new").write_text("new\n")
    rig.stop()
    inbox = InboxStore(rig.store.redis)
    item = inbox.inbox(ME)[0]
    inbox.close(item.id, ME, "done", "committed")
    rig.stop()
    assert rig.inbox() == [TEMPLATE, TEMPLATE]


def test_a_later_stop_that_passes_closes_the_open_template_item_with_its_outcome(rig):
    rig.ledger.task["pr_url"] = "https://github.com/o/r/pull/7"
    (rig.tree / "new").write_text("new\n")
    rig.stop()
    git(rig.tree, "add", "new")
    git(rig.tree, "commit", "-m", "new")
    assert rig.stop().allowed
    [item] = [item for item in InboxStore(rig.store.redis).inbox(ME) if not item.fyi]
    assert (item.state, item.reason) == ("done", f"done: {push_stop.SETTLED}")
    assert rig.stop().allowed


SEAT = "eng-1@demo"


def refused_once(rig):
    rig.ledger.task["pr_url"] = "https://github.com/o/r/pull/7"
    (rig.tree / "new").write_text("new\n")
    assert not rig.stop().allowed
    [item] = InboxStore(rig.store.redis).inbox(ME)
    return item


@pytest.mark.parametrize("seat", [SEAT, ""])
def test_an_agent_leaving_with_unpushed_work_closes_its_notice_naming_the_branch_not_pushed(monkeypatch, rig, seat):
    from scripts.inbox import exits

    monkeypatch.setenv("WORKTREE_ROOT", str(rig.root))
    item = refused_once(rig)
    inbox = InboxStore(rig.store.redis)
    exits.settle(inbox, ME, seat, "handed off its seat")
    closed = inbox.get(item.id)
    assert (closed.address, closed.state) == (ME, "done")
    assert closed.reason == f"done: {ME} handed off its seat; its branch {BRANCH} was not pushed"
    assert inbox.inbox(SEAT) == []
    assert inbox.pending_items("swarm") == []


def test_an_agent_leaving_after_its_work_reached_origin_closes_its_notice_naming_the_branch_pushed(monkeypatch, rig):
    from scripts.inbox import exits

    monkeypatch.setenv("WORKTREE_ROOT", str(rig.root))
    item = refused_once(rig)
    git(rig.tree, "add", "new")
    git(rig.tree, "commit", "-m", "new")
    git(rig.tree, "push", "origin", f"HEAD:refs/heads/{BRANCH}")
    inbox = InboxStore(rig.store.redis)
    exits.settle(inbox, ME, SEAT, "retired after the swarm idle limit")
    closed = inbox.get(item.id)
    assert closed.state == "done"
    assert closed.reason == f"done: {ME} retired after the swarm idle limit; its branch {BRANCH} was pushed"
    assert inbox.mailbox(SEAT) == []


def test_an_agent_leaving_with_no_branch_of_its_own_closes_its_notice_saying_so(monkeypatch, rig, tmp_path):
    from scripts.inbox import exits

    item = refused_once(rig)
    monkeypatch.setenv("WORKTREE_ROOT", str(tmp_path / "empty"))
    inbox = InboxStore(rig.store.redis)
    exits.settle(inbox, ME, SEAT, "exited")
    assert (
        inbox.get(item.id).reason
        == f"done: {ME} exited; its worktree was not found, so whether its branch was pushed is unknown"
    )


def test_an_agent_leaving_names_every_branch_it_left_off_origin(monkeypatch, rig):
    from scripts.inbox import exits

    monkeypatch.setenv("WORKTREE_ROOT", str(rig.root))
    item = refused_once(rig)
    second = rig.root / "repo" / f"{BRANCH}-2"
    git(rig.seed, "worktree", "add", "-b", f"{BRANCH}-2", str(second), "origin/dev")
    (second / "more").write_text("more\n")
    inbox = InboxStore(rig.store.redis)
    exits.settle(inbox, ME, SEAT, "exited")
    assert inbox.get(item.id).reason == f"done: {ME} exited; its branch {BRANCH}, {BRANCH}-2 was not pushed"


def test_other_mail_of_a_leaving_agent_still_moves_to_its_seat(monkeypatch, rig):
    from scripts.inbox import exits

    monkeypatch.setenv("WORKTREE_ROOT", str(rig.root))
    refused_once(rig)
    inbox = InboxStore(rig.store.redis)
    other = inbox.send("swarm", ME, "Your pull request checks failed.")
    exits.settle(inbox, ME, SEAT, "handed off its seat")
    assert [(item.id, item.state) for item in inbox.inbox(SEAT)] == [(other.id, "pending")]


def test_a_live_agents_notice_stays_open_until_a_stop_passes(rig):
    item = refused_once(rig)
    assert InboxStore(rig.store.redis).get(item.id).state not in ("done", "cancelled")
    assert not rig.stop().allowed
    git(rig.tree, "add", "new")
    git(rig.tree, "commit", "-m", "new")
    assert rig.stop().allowed
    assert InboxStore(rig.store.redis).get(item.id).reason == f"done: {push_stop.SETTLED}"


def test_pushed_work_without_a_pull_request_or_a_line_since_the_push_is_refused(rig):
    rig.commit()
    decision = rig.stop()
    assert (decision.allowed, decision.reason) == (False, PROGRESS.format(swarm=SLUG))
    assert rig.remote_head()
    assert rig.inbox() == [PROGRESS.format(swarm=SLUG)]


@pytest.mark.parametrize("debt", ["progress", "git", "both"])
def test_refusal_names_the_missing_step_and_progress_command(rig, debt):
    if debt == "git":
        refuse_the_push(rig)
    else:
        rig.commit()
        rig.stop()
        if debt == "both":
            (rig.tree / "readme").write_text("changed\n")
    wait_on(rig, {"kind": "checks", "target": "https://github.com/o/r/pull/7", "task": "t1"})
    decision = rig.stop()
    assert not decision.allowed
    command = f'agentihooks swarm {SLUG} progress --doing "Describe current work" --ends-when "Describe completion"'
    if debt in {"progress", "both"}:
        assert "Pushed work has no recorded progress since the push." in decision.reason
        assert command in decision.reason
        assert "A checks wait does not waive recording progress." in decision.reason
    if debt == "progress":
        assert "uncommitted or unpushed" not in decision.reason
    else:
        assert "uncommitted or unpushed" in decision.reason
    assert decision.reason in rig.inbox()


@pytest.mark.parametrize("dirty", [False, True])
def test_progress_notice_is_deduplicated_and_settled_after_recording(
    rig: Any, monkeypatch: pytest.MonkeyPatch, dirty: bool
) -> None:
    monkeypatch.setenv("GIT_COMMITTER_DATE", f"@{NOW // 1000 - 1} +0000")
    rig.commit()
    git(rig.tree, "push", "-u", "origin", BRANCH)
    Progress(rig.store.redis, SLUG).outcome(ME, "pushed", NOW - 10)
    if dirty:
        (rig.tree / "readme").write_text("changed\n")
    reason = rig.stop().reason
    assert rig.stop().reason == reason
    assert rig.inbox() == [reason]
    inbox = InboxStore(rig.store.redis)
    [notice] = inbox.inbox(ME)
    assert push_stop.is_notice(notice)
    assert not push_stop.is_notice(SimpleNamespace(sender="other", text=reason))
    assert not push_stop.is_notice(SimpleNamespace(sender="swarm", text="Other work"))
    (rig.tree / "readme").write_text("seed\n")
    rig.ledger.events.append({"by": ME, "at": NOW + 1, "kind": "comment added"})
    assert rig.stop().allowed
    settled = inbox.get(notice.id)
    assert (settled.state, settled.reason) == ("done", f"done: {push_stop.SETTLED}")


def test_a_ledger_line_by_the_agent_after_the_push_lets_the_stop_through(rig):
    rig.commit()
    rig.stop()
    rig.ledger.events.append({"by": "swarm", "at": NOW + 1, "kind": "comment added"})
    rig.ledger.events.append({"by": ME, "at": NOW, "kind": "comment added"})
    assert not rig.stop().allowed
    rig.ledger.events.append({"by": ME, "at": NOW + 1, "kind": "comment added"})
    assert rig.stop().allowed


def test_a_push_the_agent_made_itself_counts_from_its_recorded_outcome(
    rig: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GIT_COMMITTER_DATE", f"@{NOW // 1000 - 1} +0000")
    rig.commit()
    git(rig.tree, "push", "-u", "origin", BRANCH)
    Progress(rig.store.redis, SLUG).outcome(ME, "pushed", NOW - 10)
    assert not rig.stop().allowed
    rig.ledger.events.append({"by": ME, "at": NOW - 5, "kind": "comment added"})
    assert rig.stop().allowed
    assert rig.ledger.comments == []


def test_another_outcome_after_the_push_lets_the_stop_through(rig: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GIT_COMMITTER_DATE", f"@{NOW // 1000 - 1} +0000")
    rig.commit()
    git(rig.tree, "push", "-u", "origin", BRANCH)
    Progress(rig.store.redis, SLUG).outcome(ME, "pull request opened", NOW - 10)
    assert rig.stop().allowed


def test_a_refused_push_refuses_the_stop(rig):
    rig.ledger.task["pr_url"] = "https://github.com/o/r/pull/7"
    other = rig.root / "other"
    git(rig.seed, "worktree", "add", "-b", "elsewhere", str(other), "origin/dev")
    (other / "theirs").write_text("theirs")
    git(other, "add", "theirs")
    git(other, "commit", "-m", "theirs")
    theirs = git(other, "rev-parse", "HEAD")
    git(other, "push", "origin", f"HEAD:refs/heads/{BRANCH}")
    rig.commit()
    assert rig.stop().reason == TEMPLATE
    assert rig.remote_head() == theirs
    assert rig.ledger.comments == []


def test_a_numbered_second_worktree_in_another_repo_is_pushed_too(rig):
    second = rig.root / "other-repo" / f"{BRANCH}-2"
    git(rig.seed, "worktree", "add", "-b", f"{BRANCH}-2", str(second), "origin/dev")
    rig.ledger.task["pr_url"] = "https://github.com/o/r/pull/7"
    (second / "more").write_text("more")
    git(second, "add", "more")
    git(second, "commit", "-m", "more")
    assert rig.stop().allowed
    assert git(rig.seed, "ls-remote", str(rig.origin), f"refs/heads/{BRANCH}-2")


PREDECESSOR = "engineer-100001-0009"


def continuing(rig, ref=f"origin/{PREDECESSOR}"):
    rig.ledger.task.update(
        branch=BRANCH, handoff_envelope={"continue_from": ref}, pr_url="https://github.com/o/r/pull/7"
    )


def remote(rig, branch):
    return git(rig.seed, "ls-remote", str(rig.origin), f"refs/heads/{branch}").split("\t")[0]


def test_a_continuation_pushes_its_head_to_the_retained_pull_request_branch_not_its_own_name(rig):
    rig.commit("before")
    git(rig.tree, "push", "origin", f"HEAD:refs/heads/{PREDECESSOR}")
    continuing(rig)
    head = rig.commit()
    assert rig.stop().allowed
    assert remote(rig, PREDECESSOR) == head
    assert rig.remote_head() == ""
    assert git(rig.tree, "rev-parse", "--abbrev-ref", "@{upstream}") == f"origin/{PREDECESSOR}"
    assert rig.ledger.comments == [
        ("demo", "t1", record_text("https://github.com/o/r.git", PREDECESSOR, head), "swarm")
    ]


def test_a_retained_branch_head_does_not_descend_from_is_left_alone_and_its_own_branch_is_pushed(rig):
    (rig.seed / "elsewhere").write_text("elsewhere")
    git(rig.seed, "add", "elsewhere")
    git(rig.seed, "commit", "-m", "elsewhere")
    git(rig.seed, "push", "origin", f"HEAD:refs/heads/{PREDECESSOR}")
    unrelated = git(rig.seed, "rev-parse", "HEAD")
    continuing(rig)
    head = rig.commit()
    assert rig.stop().allowed
    assert rig.remote_head() == head
    assert remote(rig, PREDECESSOR) == unrelated


def test_the_push_gets_the_time_left_plus_the_reserve_less_the_floor(monkeypatch, rig):
    budgets = []
    monkeypatch.setattr(push_stop, "push", lambda tree, branch, seconds: budgets.append(seconds) or True)
    monkeypatch.setattr(rig.gate, "left", lambda: 10.0)
    rig.ledger.task["pr_url"] = "https://github.com/o/r/pull/7"
    rig.commit()
    rig.stop()
    assert budgets == [10.0 + RESERVE_S - FLOOR_S]


def test_a_retained_branch_deleted_from_origin_is_not_recreated(rig):
    rig.commit("before")
    git(rig.tree, "push", "origin", f"HEAD:refs/heads/{PREDECESSOR}")
    git(rig.origin, "update-ref", "-d", f"refs/heads/{PREDECESSOR}")
    continuing(rig)
    rig.commit()
    assert rig.stop().reason == TEMPLATE
    assert remote(rig, PREDECESSOR) == ""
    assert rig.remote_head() == ""


@pytest.mark.parametrize("ref", ["origin/dev", "fresh", ""])
def test_a_protected_or_fresh_continuation_pushes_its_own_branch(rig, ref):
    dev = remote(rig, "dev")
    continuing(rig, ref)
    head = rig.commit()
    assert rig.stop().allowed
    assert rig.remote_head() == head
    assert remote(rig, "dev") == dev


def test_a_worktree_on_dev_or_main_is_never_pushed(rig):
    rig.ledger.task["pr_url"] = "https://github.com/o/r/pull/7"
    dev = git(rig.seed, "rev-parse", "origin/dev")
    git(rig.tree, "switch", "-c", "main", "origin/dev")
    rig.commit()
    assert rig.stop().allowed
    assert git(rig.seed, "ls-remote", str(rig.origin)).split("\t")[0] == dev
    assert git(rig.seed, "ls-remote", str(rig.origin), "refs/heads/main") == ""
    assert rig.remote_head() == ""


def test_another_agents_worktree_is_left_alone(rig):
    rig.commit()
    (rig.tree / "new").write_text("new\n")
    assert rig.stop(Who(name="engineer@100001-0002", swarm=SLUG, lane="eng", task="t1")).allowed
    assert rig.remote_head() == ""


@pytest.mark.parametrize(
    "who",
    [
        Who(name="master@100001-0003", swarm=SLUG, lane="master", task="t1"),
        Who(name="planner@100001-0004", swarm=SLUG, lane="plan", task="t1"),
        Who(name=ME, swarm="", task="t1"),
        Who(name=ME, swarm=SLUG, lane="eng", task=""),
    ],
)
def test_a_master_a_planner_and_the_operators_sessions_are_never_gated(rig, who):
    rig.ledger.state = lambda slug: {"tasks": [rig.ledger.task], "_meta": {"events": []}}
    own = rig.root / "repo" / plain(who.name)
    if not own.exists():
        git(rig.seed, "worktree", "add", "-b", plain(who.name), str(own), "origin/dev")
    (own / "work").write_text("work")
    git(own, "add", "work")
    git(own, "commit", "-m", "work")
    (own / "new").write_text("new\n")
    assert rig.stop(who).allowed
    assert git(rig.seed, "ls-remote", "--heads", str(rig.origin)).count("refs/heads/") == 1


def test_a_plan_task_is_never_gated(rig):
    rig.ledger.task["kind"] = "plan"
    rig.commit()
    (rig.tree / "new").write_text("new\n")
    assert rig.stop().allowed
    assert rig.remote_head() == ""


def test_the_record_links_branch_and_head_on_github_and_names_them_elsewhere():
    sha = "a" * 40
    for remote in ("git@github.com:o/r.git", "https://github.com/o/r.git", "https://github.com/o/r"):
        assert record_text(remote, "engineer-1", sha) == (
            "The stop hook pushed the task branch https://github.com/o/r/tree/engineer-1 with its head at "
            f"https://github.com/o/r/commit/{sha}"
        )
    assert record_text("/srv/origin.git", "engineer-1", sha) == (
        "The stop hook pushed the task branch engineer-1 to origin"
    )


class DownLedger(FakeLedger):
    def state(self, slug):
        raise SwarmError("ledger demo: ledger server not answering")

    def comment(self, slug, task_id, text, by):
        raise SwarmError("ledger demo: ledger server not answering")


def test_a_ledger_outage_still_pushes_and_refuses_dirty_work(rig):
    rig.gate._ledger = lambda: DownLedger({})
    head = rig.commit()
    assert rig.stop().allowed
    assert rig.remote_head() == head
    assert Progress(rig.store.redis, SLUG).read(ME).outcome == "pushed"
    (rig.tree / "new").write_text("new\n")
    assert rig.stop().reason == TEMPLATE


def test_a_refused_record_keeps_the_push(rig):
    class Refusing(FakeLedger):
        def comment(self, slug, task_id, text, by):
            raise SwarmError("ledger demo refused")

    refusing = Refusing(rig.ledger.task)
    rig.gate._ledger = lambda: refusing
    head = rig.commit()
    assert rig.stop().reason == PROGRESS.format(swarm=SLUG)
    assert rig.remote_head() == head


def test_a_branch_with_no_work_of_its_own_stops_freely_after_a_pushed_outcome(rig):
    Progress(rig.store.redis, SLUG).outcome(ME, "pushed", NOW - 10)
    assert rig.stop().allowed


def test_a_pushed_outcome_at_zero_is_answered_only_by_a_later_line(rig):
    rig.commit()
    git(rig.tree, "push", "-u", "origin", BRANCH)
    Progress(rig.store.redis, SLUG).outcome(ME, "pushed", 0)
    rig.ledger.events.append({"by": ME, "at": 0, "kind": "comment added"})
    assert not rig.stop().allowed


def test_a_task_the_ledger_no_longer_holds_is_not_gated(rig):
    rig.ledger.task["id"] = "t9"
    rig.commit()
    (rig.tree / "new").write_text("new\n")
    assert rig.stop().allowed
    assert rig.remote_head() == ""


@pytest.mark.parametrize("meta", [None, {}])
def test_a_ledger_with_no_events_counts_as_no_line_since_the_push(rig, meta):
    rig.commit()
    git(rig.tree, "push", "-u", "origin", BRANCH)
    Progress(rig.store.redis, SLUG).outcome(ME, "pushed", NOW - 10)
    doc = {"tasks": [rig.ledger.task]} | ({} if meta is None else {"_meta": meta})
    rig.ledger.state = lambda slug: doc
    assert rig.stop().reason == PROGRESS.format(swarm=SLUG)


def test_worktrees_sit_under_the_configured_root_or_the_home_default(monkeypatch, tmp_path):
    monkeypatch.setenv("WORKTREE_ROOT", str(tmp_path / "trees"))
    assert PushStop().root() == str(tmp_path / "trees")
    monkeypatch.delenv("WORKTREE_ROOT")
    assert PushStop().root() == Path.home() / "dev" / "worktrees"


def test_the_clock_is_epoch_milliseconds():
    import time

    before = int(time.time() * 1000)
    assert before <= PushStop().now() <= int(time.time() * 1000)


def test_git_runs_in_the_worktree_with_a_timeout(monkeypatch):
    seen = []
    monkeypatch.setattr(push_stop.subprocess, "run", lambda argv, **kw: seen.append((argv, kw)))
    push_stop.git("/w", "status")
    assert seen == [(["git", "-C", "/w", "status"], {"capture_output": True, "text": True, "timeout": 60})]


def test_a_count_git_cannot_answer_is_zero(tmp_path):
    assert count(tmp_path, "HEAD") == 0


def install_gate(rig, code, before=""):
    log = rig.root / "gate.log"
    gate = rig.tree / "scripts" / "ci_prepush"
    gate.mkdir(parents=True)
    (rig.tree / "scripts" / "__init__.py").write_text("")
    (gate / "__init__.py").write_text("")
    (gate / "__main__.py").write_text(
        "import os\n"
        f"with open({str(log)!r}, 'a') as log:\n"
        "    log.write(os.getcwd() + ' ' + os.environ.get('AGENTIHOOKS_ALLOW_LOCAL_TEST_RUN', '') + '\\n')\n"
        "print('gate output')\n"
        "print('gate errors', file=__import__('sys').stderr)\n"
        f"{before}raise SystemExit({code})\n"
    )
    git(rig.tree, "add", "scripts")
    git(rig.tree, "commit", "-m", "gate")
    return log


def test_a_failing_pre_push_gate_keeps_the_branch_off_origin_and_names_the_worktree(monkeypatch, rig):
    monkeypatch.delenv("AGENTIHOOKS_ALLOW_LOCAL_TEST_RUN", raising=False)
    rig.ledger.task["pr_url"] = "https://github.com/o/r/pull/7"
    log = install_gate(rig, 1)
    decision = rig.stop()
    assert (decision.allowed, decision.reason) == (False, f"{TEMPLATE} {GATE_FAILED.format(path=rig.tree)}")
    assert rig.remote_head() == ""
    assert rig.ledger.comments == []
    assert log.read_text() == f"{rig.tree} \n"


def test_a_passing_pre_push_gate_runs_in_the_worktree_with_the_local_test_setting_then_pushes(capfd, monkeypatch, rig):
    monkeypatch.setenv("AGENTIHOOKS_ALLOW_LOCAL_TEST_RUN", "true")
    rig.ledger.task["pr_url"] = "https://github.com/o/r/pull/7"
    log = install_gate(rig, 0)
    capfd.readouterr()
    assert rig.stop().allowed
    assert rig.remote_head() == git(rig.tree, "rev-parse", "HEAD")
    assert log.read_text() == f"{rig.tree} true\n"
    assert capfd.readouterr() == ("", "")


def test_a_head_the_gate_already_passed_is_pushed_without_running_it_again(rig):
    from scripts.ci_prepush import stamp_path

    rig.ledger.task["pr_url"] = "https://github.com/o/r/pull/7"
    log = install_gate(rig, 1)
    head = git(rig.tree, "rev-parse", "HEAD")
    stamp_path(rig.tree).write_text(head)
    assert rig.stop().allowed
    assert rig.remote_head() == head
    assert not log.exists()


def test_the_failure_text_is_exact():
    assert GATE_FAILED.format(path="/w") == (
        "The pre push gate failed in /w, so the stop hook did not push it. "
        "Run python -m scripts.ci_prepush there, fix what fails and commit."
    )
    assert GATE_SLOW.format(path="/w", seconds=8.0) == (
        "The pre push gate did not finish in 8 s in /w, so the stop hook did not push it. "
        "Run python -m scripts.ci_prepush there and commit."
    )


def gone(pid):
    status = Path(f"/proc/{pid}/status")
    for _ in range(40):
        try:
            if "State:\tZ" in status.read_text():
                return True
        except (FileNotFoundError, ProcessLookupError):
            return True
        time.sleep(0.05)
    return False


def test_a_pre_push_gate_past_its_timeout_is_killed_with_its_children_and_keeps_the_branch_off_origin(monkeypatch, rig):
    rig.ledger.task["pr_url"] = "https://github.com/o/r/pull/7"
    pid = rig.root / "child.pid"
    slow = (
        "import subprocess, time\n"
        "import sys\n"
        "stubborn = 'import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); time.sleep(300)'\n"
        "child = subprocess.Popen([sys.executable, '-c', stubborn])\n"
        f"open({str(pid)!r}, 'w').write(str(child.pid))\n"
        "time.sleep(30)\n"
    )
    install_gate(rig, 0, before=slow)
    monkeypatch.setattr(push_stop, "CONDITIONS_TIMEOUT_SEC", RESERVE_S + 2.26)
    rig.ticks[:] = [0.0]
    decision = rig.stop(started=0.0)
    assert (decision.allowed, decision.reason) == (False, f"{TEMPLATE} {GATE_SLOW.format(path=rig.tree, seconds=2.3)}")
    assert rig.remote_head() == ""
    assert gone(int(pid.read_text()))


@pytest.mark.feature("push-stop-old-copy")
def test_the_reserve_holds_the_measured_push_and_ledger_write_and_the_floor_is_one_second():
    assert (RESERVE_S, FLOOR_S) == (3.5, 1.0)


def test_the_late_text_is_exact():
    assert GATE_LATE.format(path="/w") == (
        "The stop hook had too little time left to run the pre push gate in /w, so it did not push it. "
        "Run python -m scripts.ci_prepush there and commit."
    )


def second_tree_with_work(rig):
    second = rig.root / "other-repo" / f"{BRANCH}-2"
    git(rig.seed, "worktree", "add", "-b", f"{BRANCH}-2", str(second), "origin/dev")
    (second / "more").write_text("more")
    git(second, "add", "more")
    git(second, "commit", "-m", "more")
    return second


def slow_origin(rig: Any, seconds: int) -> None:
    """Holds a push of the agent's first branch at origin; its second worktree's push goes through."""
    hook = rig.origin / "hooks" / "pre-receive"
    hook.write_text(f'#!/bin/sh\nread old new ref\n[ "$ref" != "refs/heads/{BRANCH}" ] || sleep {seconds}\n')
    hook.chmod(0o755)


def test_under_a_slow_push_a_later_gate_is_killed_with_the_reserve_left_inside_the_stop_condition(
    monkeypatch: pytest.MonkeyPatch, rig: Any
) -> None:
    rig.ledger.task["pr_url"] = "https://github.com/o/r/pull/7"
    second_tree_with_work(rig)
    install_gate(rig, 0, before="import time\ntime.sleep(30)\n")
    timeout = RESERVE_S + FLOOR_S + 4
    monkeypatch.setattr(push_stop, "CONDITIONS_TIMEOUT_SEC", timeout)
    clock, waits = charge(monkeypatch, rig, gate=30, push=2, write=0.5, second_push=2)
    decision = rig.stop(started=0.0)
    assert remote(rig, f"{BRANCH}-2")
    assert (decision.allowed, decision.reason) == (False, f"{TEMPLATE} {GATE_SLOW.format(path=rig.tree, seconds=2.5)}")
    assert rig.remote_head() == ""
    assert waits == pytest.approx([timeout - FLOOR_S, timeout - 2 - 0.5 - RESERVE_S])
    assert clock[0] == pytest.approx(timeout - RESERVE_S)


def test_under_a_slow_push_a_later_gate_with_less_than_the_floor_left_never_starts(
    monkeypatch: pytest.MonkeyPatch, rig: Any
) -> None:
    rig.ledger.task["pr_url"] = "https://github.com/o/r/pull/7"
    second_tree_with_work(rig)
    log = install_gate(rig, 0)
    timeout = RESERVE_S + FLOOR_S + 0.5
    monkeypatch.setattr(push_stop, "CONDITIONS_TIMEOUT_SEC", timeout)
    clock, waits = charge(monkeypatch, rig, gate=1, push=1, write=0, second_push=1)
    decision = rig.stop(started=0.0)
    assert remote(rig, f"{BRANCH}-2")
    assert (decision.allowed, decision.reason) == (False, f"{TEMPLATE} {GATE_LATE.format(path=rig.tree)}")
    assert rig.remote_head() == ""
    assert not log.exists()
    assert waits == pytest.approx([timeout - FLOOR_S])
    assert clock[0] == pytest.approx(1)


def test_a_gate_left_exactly_the_floor_is_started_with_that_budget(monkeypatch, rig):
    install_gate(rig, 0)
    waits = []

    class Gate:
        def wait(self, seconds):
            waits.append(seconds)
            return 0

    monkeypatch.setattr(
        push_stop,
        "subprocess",
        SimpleNamespace(Popen=lambda *a, **kw: Gate(), DEVNULL=subprocess.DEVNULL, TimeoutExpired=TimeoutError),
    )
    tree = push_stop.Tree(rig.tree, BRANCH, False, 1, 1)
    assert push_stop.gate_refusal(tree, lambda: FLOOR_S) is None
    assert waits == [FLOOR_S]
    assert push_stop.gate_refusal(tree, lambda: FLOOR_S - 0.01) == GATE_LATE.format(path=rig.tree)
    assert waits == [FLOOR_S]


def test_a_gate_left_just_under_the_floor_never_starts(monkeypatch, rig):
    rig.ledger.task["pr_url"] = "https://github.com/o/r/pull/7"
    log = install_gate(rig, 0)
    monkeypatch.setattr(push_stop, "CONDITIONS_TIMEOUT_SEC", RESERVE_S + FLOOR_S - 0.01)
    rig.ticks[:] = [0.0]
    decision = rig.stop(started=0.0)
    assert (decision.allowed, decision.reason) == (False, f"{TEMPLATE} {GATE_LATE.format(path=rig.tree)}")
    assert rig.remote_head() == ""
    assert not log.exists()


def test_the_gate_budget_counts_from_when_the_hook_started_not_from_when_the_gate_starts(monkeypatch, rig):
    rig.ledger.task["pr_url"] = "https://github.com/o/r/pull/7"
    log = install_gate(rig, 0)
    monkeypatch.setattr(push_stop, "CONDITIONS_TIMEOUT_SEC", RESERVE_S + FLOOR_S + 4)
    rig.ticks[:] = [4.5, 4.5]
    decision = rig.stop(started=0.0)
    assert (decision.allowed, decision.reason) == (False, f"{TEMPLATE} {GATE_LATE.format(path=rig.tree)}")
    assert not log.exists()


def test_the_hook_clock_is_the_injected_clock_or_the_monotonic_clock():
    assert PushStop(clock=lambda: 42.5).clock() == 42.5
    assert abs(PushStop().clock() - time.monotonic()) < 1


def test_the_hook_start_is_read_when_the_gate_is_built():
    assert PushStop(clock=lambda: 7.0).started == 7.0


def test_the_pull_request_reader_is_the_injected_reader_or_the_ledger_events_view():
    from scripts.swarm.ledger_events import view

    def reader(url):
        return None

    assert PushStop(github=reader).github() is reader
    assert PushStop().github() is view


class CostedProcess:
    """A real process that takes a fixed time on the test's clock, cut off there once that passes its timeout."""

    def __init__(self, process: subprocess.Popen[Any], cost: float, clock: list[float], waits: list[float]) -> None:
        self.process, self.pid = process, process.pid
        self.cost, self.clock, self.waits = cost, clock, waits

    def wait(self, timeout: float | None = None) -> int:
        if timeout is not None:
            self.waits.append(timeout)
            self.clock[0] += min(self.cost, timeout)
            if self.cost > timeout:
                raise subprocess.TimeoutExpired("costed", timeout)
        return self.process.wait()


def charge(
    monkeypatch: pytest.MonkeyPatch, rig: Any, gate: float, push: float, write: float, second_push: float
) -> tuple[list[float], list[float]]:
    """The clock the stop gate reads, moved only by these costs, and the time each process was given."""
    clock: list[float] = [0.0]
    waits: list[float] = []
    comment = rig.ledger.comment

    def start(argv: list[str], **options: Any) -> CostedProcess:
        cost = gate
        if "push" in argv:
            cost = second_push if f"{BRANCH}-2" in argv[-1] else push
        return CostedProcess(subprocess.Popen(argv, **options), cost, clock, waits)

    def slow_comment(*args: Any, **fields: Any) -> None:
        clock[0] += write
        comment(*args, **fields)

    monkeypatch.setattr(
        push_stop,
        "subprocess",
        SimpleNamespace(
            Popen=start, run=subprocess.run, DEVNULL=subprocess.DEVNULL, TimeoutExpired=subprocess.TimeoutExpired
        ),
    )
    monkeypatch.setattr(rig.ledger, "comment", slow_comment)
    monkeypatch.setattr(rig.gate, "_clock", lambda: clock[0])
    return clock, waits


def test_a_passing_gate_followed_by_a_slow_push_and_ledger_write_ends_inside_the_stop_condition(
    monkeypatch: pytest.MonkeyPatch, rig: Any
) -> None:
    rig.ledger.task["pr_url"] = "https://github.com/o/r/pull/7"
    log = install_gate(rig, 0)
    timeout = RESERVE_S + 3
    monkeypatch.setattr(push_stop, "CONDITIONS_TIMEOUT_SEC", timeout)
    clock, waits = charge(monkeypatch, rig, gate=1.5, push=2.3, write=0.52, second_push=0)
    assert rig.stop(started=0.0).allowed
    assert log.exists()
    assert rig.remote_head() == git(rig.tree, "rev-parse", "HEAD")
    assert len(rig.ledger.comments) == 1
    assert waits == pytest.approx([3, timeout - 1.5 - FLOOR_S])
    assert clock[0] == pytest.approx(1.5 + 2.3 + 0.52)
    assert clock[0] <= timeout


def test_a_push_past_the_time_a_full_length_gate_leaves_is_cut_off_inside_the_stop_condition(
    monkeypatch: pytest.MonkeyPatch, rig: Any
) -> None:
    rig.ledger.task["pr_url"] = "https://github.com/o/r/pull/7"
    log = install_gate(rig, 0)
    slow_origin(rig, 8)
    timeout = RESERVE_S + 3
    monkeypatch.setattr(push_stop, "CONDITIONS_TIMEOUT_SEC", timeout)
    clock, waits = charge(monkeypatch, rig, gate=3, push=8, write=0.52, second_push=0)
    decision = rig.stop(started=0.0)
    assert (decision.allowed, decision.reason) == (False, TEMPLATE)
    assert log.exists()
    assert rig.remote_head() == ""
    assert rig.ledger.comments == []
    assert waits == pytest.approx([3, timeout - 3 - FLOOR_S])
    assert clock[0] == pytest.approx(timeout - FLOOR_S)


def test_the_push_late_text_is_exact():
    assert PUSH_LATE.format(path="/w") == (
        "The stop hook had too little time left to push /w, so it did not push it. Push it yourself."
    )


def test_a_worktree_without_a_gate_is_pushed_with_exactly_the_reserve_left(monkeypatch, rig):
    rig.ledger.task["pr_url"] = "https://github.com/o/r/pull/7"
    rig.commit()
    monkeypatch.setattr(push_stop, "CONDITIONS_TIMEOUT_SEC", RESERVE_S)
    rig.ticks[:] = [0.0, 0.0]
    assert rig.stop(started=0.0).allowed
    assert rig.remote_head() == git(rig.tree, "rev-parse", "HEAD")


def test_a_worktree_without_a_gate_is_not_pushed_with_less_than_the_reserve_left(monkeypatch, rig):
    rig.ledger.task["pr_url"] = "https://github.com/o/r/pull/7"
    rig.commit()
    monkeypatch.setattr(push_stop, "CONDITIONS_TIMEOUT_SEC", RESERVE_S - 0.01)
    rig.ticks[:] = [0.0]
    decision = rig.stop(started=0.0)
    assert (decision.allowed, decision.reason) == (False, f"{TEMPLATE} {PUSH_LATE.format(path=rig.tree)}")
    assert rig.remote_head() == ""
    assert rig.ledger.comments == []


def test_a_passing_gate_is_followed_by_the_push_time_check(monkeypatch, rig):
    rig.ledger.task["pr_url"] = "https://github.com/o/r/pull/7"
    install_gate(rig, 0)
    monkeypatch.setattr(push_stop, "CONDITIONS_TIMEOUT_SEC", RESERVE_S + FLOOR_S + 4)
    rig.ticks[:] = [0.0, 5.5]
    decision = rig.stop(started=0.0)
    assert (decision.allowed, decision.reason) == (False, f"{TEMPLATE} {PUSH_LATE.format(path=rig.tree)}")
    assert rig.remote_head() == ""


def test_under_a_slow_push_a_later_worktree_without_a_gate_is_not_pushed_past_the_stop_condition(
    monkeypatch: pytest.MonkeyPatch, rig: Any
) -> None:
    rig.ledger.task["pr_url"] = "https://github.com/o/r/pull/7"
    second_tree_with_work(rig)
    rig.commit()
    timeout = RESERVE_S + 2
    monkeypatch.setattr(push_stop, "CONDITIONS_TIMEOUT_SEC", timeout)
    clock, waits = charge(monkeypatch, rig, gate=0, push=1, write=0, second_push=3)
    decision = rig.stop(started=0.0)
    assert remote(rig, f"{BRANCH}-2")
    assert (decision.allowed, decision.reason) == (False, f"{TEMPLATE} {PUSH_LATE.format(path=rig.tree)}")
    assert rig.remote_head() == ""
    assert waits == pytest.approx([timeout - FLOOR_S])
    assert clock[0] == pytest.approx(3)


def test_a_pre_push_gate_killed_by_a_signal_keeps_the_branch_off_origin(rig):
    rig.ledger.task["pr_url"] = "https://github.com/o/r/pull/7"
    install_gate(rig, "os.kill(os.getpid(), 9)")
    decision = rig.stop()
    assert (decision.allowed, decision.reason) == (False, f"{TEMPLATE} {GATE_FAILED.format(path=rig.tree)}")
    assert rig.remote_head() == ""


def test_a_pushed_head_with_dirty_files_never_runs_the_gate(rig):
    rig.ledger.task["pr_url"] = "https://github.com/o/r/pull/7"
    log = install_gate(rig, 1)
    git(rig.tree, "push", "origin", f"HEAD:refs/heads/{BRANCH}")
    (rig.tree / "readme").write_text("changed\n")
    decision = rig.stop()
    assert (decision.allowed, decision.reason) == (False, TEMPLATE)
    assert not log.exists()


@pytest.mark.parametrize("with_gate", [False, True])
def test_a_push_slower_than_the_budget_is_cut_off_inside_the_stop_condition(
    monkeypatch: pytest.MonkeyPatch, rig: Any, with_gate: bool
) -> None:
    rig.ledger.task["pr_url"] = "https://github.com/o/r/pull/7"
    if with_gate:
        install_gate(rig, 0)
    else:
        rig.commit()
    slow_origin(rig, 30)
    timeout = RESERVE_S + 2
    monkeypatch.setattr(push_stop, "CONDITIONS_TIMEOUT_SEC", timeout)
    clock, waits = charge(monkeypatch, rig, gate=1, push=8, write=0.5, second_push=0)
    decision = rig.stop(started=0.0)
    assert (decision.allowed, decision.reason) == (False, TEMPLATE)
    assert rig.remote_head() == ""
    assert rig.ledger.comments == []
    assert waits == pytest.approx([2, timeout - 1 - FLOOR_S] if with_gate else [timeout - FLOOR_S])
    assert clock[0] == pytest.approx(timeout - FLOOR_S)


@pytest.mark.wall_clock
def test_a_slow_push_is_cut_off_in_real_time(monkeypatch: pytest.MonkeyPatch, rig: Any) -> None:
    rig.ledger.task["pr_url"] = "https://github.com/o/r/pull/7"
    rig.commit()
    slow_origin(rig, 60)
    monkeypatch.setattr(push_stop, "CONDITIONS_TIMEOUT_SEC", RESERVE_S)
    monkeypatch.setattr(rig.gate, "_clock", lambda: 0.0)
    started = time.monotonic()
    decision = rig.stop(started=0.0)
    took = time.monotonic() - started
    assert (decision.allowed, decision.reason) == (False, TEMPLATE)
    assert rig.remote_head() == ""
    assert RESERVE_S - FLOOR_S <= took < 30


@pytest.mark.parametrize(("spent", "late"), [(1.0, False), (2.5, True)])
def test_a_second_push_is_cut_off_by_the_budget_the_first_push_left(
    monkeypatch: pytest.MonkeyPatch, rig: Any, spent: float, late: bool
) -> None:
    rig.ledger.task["pr_url"] = "https://github.com/o/r/pull/7"
    second_tree_with_work(rig)
    rig.commit()
    slow_origin(rig, 30)
    timeout = RESERVE_S + 2
    monkeypatch.setattr(push_stop, "CONDITIONS_TIMEOUT_SEC", timeout)
    clock, waits = charge(monkeypatch, rig, gate=0, push=8, write=0, second_push=spent)
    decision = rig.stop(started=0.0)
    refused = f"{TEMPLATE} {PUSH_LATE.format(path=rig.tree)}" if late else TEMPLATE
    assert (decision.allowed, decision.reason) == (False, refused)
    assert rig.remote_head() == ""
    assert remote(rig, f"{BRANCH}-2")
    assert len(rig.ledger.comments) == 1
    assert waits == pytest.approx([timeout - FLOOR_S] if late else [timeout - FLOOR_S, timeout - spent - FLOOR_S])
    assert clock[0] == pytest.approx(spent if late else timeout - FLOOR_S)


@pytest.mark.parametrize(("seconds", "expected"), [(75, 60), (2, 2)])
def test_push_keeps_the_normal_cap_and_uses_a_shorter_remaining_budget(monkeypatch, seconds, expected):
    waits = []
    process = SimpleNamespace(wait=lambda timeout: waits.append(timeout) or 0)
    monkeypatch.setattr(push_stop.subprocess, "Popen", lambda *args, **kwargs: process)
    tree = push_stop.Tree(Path("/worktree"), BRANCH, False, 1, 1)
    assert push_stop.push(tree, BRANCH, seconds)
    assert waits == [expected]


def refuse_the_push(rig):
    rig.ledger.task["pr_url"] = "https://github.com/o/r/pull/7"
    other = rig.root / "other"
    git(rig.seed, "worktree", "add", "-b", "elsewhere", str(other), "origin/dev")
    (other / "theirs").write_text("theirs")
    git(other, "add", "theirs")
    git(other, "commit", "-m", "theirs")
    git(other, "push", "origin", f"HEAD:refs/heads/{BRANCH}")
    rig.commit()
    return git(other, "rev-parse", "HEAD")


def wait_on(rig, on, at=NOW, until=NOW + 60_000):
    from scripts.swarm import idle

    idle.declare_wait(rig.store.redis, SLUG, ME, until, "waiting", at, on=on)


@pytest.mark.feature("paused-swarm-holds-stop-publication")
def test_a_paused_inbox_wait_holds_publication_until_the_same_swarm_resumes(rig: SimpleNamespace) -> None:
    from unittest.mock import patch

    rig.ledger.task["pr_url"] = RUNNING_URL
    rig.commit()
    log = install_gate(rig, 0)
    head = git(rig.tree, "rev-parse", "HEAD")
    rig.store.redis.hset(rig.store.key(SLUG, "config"), "state", "paused")
    wait_on(rig, None)
    with patch("scripts.gates.push_stop.push", wraps=push_stop.push) as publication:
        assert rig.stop().allowed
        publication.assert_not_called()
    assert not log.exists()
    assert rig.remote_head() == ""
    assert rig.ledger.comments == []
    assert Progress(rig.store.redis, SLUG).read(ME).outcome != "pushed"
    rig.store.redis.hset(rig.store.key(SLUG, "config"), "state", "running")
    assert rig.stop().allowed
    assert log.exists()
    assert rig.remote_head() == head
    assert Progress(rig.store.redis, SLUG).read(ME).outcome == "pushed"
    assert len(rig.ledger.comments) == 1


@pytest.mark.feature("paused-swarm-holds-stop-publication")
@pytest.mark.parametrize("dirty", ["work", "untracked"])
def test_a_paused_inbox_wait_still_requires_dirty_work_to_be_committed(rig: SimpleNamespace, dirty: str) -> None:
    from unittest.mock import patch

    rig.commit()
    log = install_gate(rig, 0)
    (rig.tree / dirty).write_text("uncommitted")
    rig.store.redis.hset(rig.store.key(SLUG, "config"), "state", "paused")
    wait_on(rig, None)
    with patch("scripts.gates.push_stop.push", wraps=push_stop.push) as publication:
        result = rig.stop()
        assert not result.allowed
        publication.assert_not_called()
    assert TEMPLATE in result.reason
    assert not log.exists()
    assert rig.remote_head() == ""
    assert rig.ledger.comments == []
    assert Progress(rig.store.redis, SLUG).read(ME).outcome != "pushed"


@pytest.mark.feature("paused-swarm-holds-stop-publication")
@pytest.mark.parametrize("until", [None, NOW, NOW - 1])
def test_a_paused_swarm_without_a_live_wait_retains_the_work_refusal(rig: SimpleNamespace, until: int | None) -> None:
    from unittest.mock import patch

    rig.commit()
    log = install_gate(rig, 0)
    rig.store.redis.hset(rig.store.key(SLUG, "config"), "state", "paused")
    if until is not None:
        wait_on(rig, None, at=NOW - 60_000, until=until)
    with patch("scripts.gates.push_stop.push", wraps=push_stop.push) as publication:
        result = rig.stop()
        assert not result.allowed
        publication.assert_not_called()
    assert TEMPLATE in result.reason
    assert "paused" in result.reason
    assert not log.exists()
    assert rig.remote_head() == ""
    assert rig.ledger.comments == []
    assert Progress(rig.store.redis, SLUG).read(ME).outcome != "pushed"


@pytest.mark.feature("paused-swarm-holds-stop-publication")
@pytest.mark.parametrize("another_paused", [False, True])
def test_a_running_inbox_wait_publishes_even_when_another_swarm_is_paused(
    rig: SimpleNamespace, another_paused: bool
) -> None:
    if another_paused:
        rig.store.redis.hset(
            rig.store.key("other", "config"),
            mapping={"slug": "other", "repo": "/other", "max_eng": 1, "max_ci": 0, "state": "paused"},
        )
    rig.ledger.task["pr_url"] = RUNNING_URL
    head = rig.commit()
    wait_on(rig, None)
    assert rig.stop().allowed
    assert rig.remote_head() == head
    assert Progress(rig.store.redis, SLUG).read(ME).outcome == "pushed"
    assert len(rig.ledger.comments) == 1


@pytest.mark.feature("paused-swarm-holds-stop-publication")
@pytest.mark.parametrize("dirty", [False, True])
def test_a_pause_config_redis_error_keeps_publication_and_dirty_work_obligations(
    monkeypatch: pytest.MonkeyPatch, rig: SimpleNamespace, dirty: bool
) -> None:
    from scripts.storage.errors import StoreError

    def broken(slug: str) -> NoReturn:
        raise StoreError("configuration unavailable")

    monkeypatch.setattr(rig.store, "config", broken)
    rig.ledger.task["pr_url"] = RUNNING_URL
    head = rig.commit()
    if dirty:
        (rig.tree / "work").write_text("uncommitted")
    result = rig.stop()
    assert result.allowed is not dirty
    if dirty:
        assert TEMPLATE in result.reason
    assert rig.remote_head() == head
    assert Progress(rig.store.redis, SLUG).read(ME).outcome == "pushed"
    assert len(rig.ledger.comments) == 1


def with_task(rig, state):
    rig.ledger.state = lambda slug: {
        "tasks": [rig.ledger.task, {"id": "t2", "state": state}],
        "_meta": {"events": rig.ledger.events},
    }


@pytest.mark.parametrize("state", ["open", "claimed", "pr"])
def test_a_checked_wait_on_an_open_task_lets_a_refused_push_stop(rig, state):
    theirs = refuse_the_push(rig)
    with_task(rig, state)
    wait_on(rig, {"kind": "task", "target": "t2"})
    assert rig.stop().allowed
    assert rig.remote_head() == theirs
    assert rig.inbox() == []


def test_a_checked_wait_on_an_open_task_lets_an_unpushed_commit_stop(rig, monkeypatch):
    monkeypatch.setattr(push_stop, "push", lambda tree, branch, seconds: False)
    rig.ledger.task["pr_url"] = "https://github.com/o/r/pull/7"
    rig.commit()
    with_task(rig, "claimed")
    wait_on(rig, {"kind": "task", "target": "t2"})
    assert rig.stop().allowed
    assert rig.remote_head() == ""


def test_an_unpushed_commit_with_no_wait_is_refused(rig):
    refuse_the_push(rig)
    with_task(rig, "claimed")
    assert rig.stop().reason == TEMPLATE


@pytest.mark.parametrize("state", ["done", "blocked"])
def test_a_wait_on_a_finished_task_still_refuses_the_stop(rig, state):
    refuse_the_push(rig)
    with_task(rig, state)
    wait_on(rig, {"kind": "task", "target": "t2"})
    assert rig.stop().reason == TEMPLATE
    assert rig.inbox() == [TEMPLATE]


@pytest.mark.parametrize(
    "on",
    [
        None,
        {"kind": "checks", "target": "https://github.com/o/r/pull/7"},
        {"kind": "task", "target": "t9"},
        {"kind": "task", "target": "t1"},
    ],
)
def test_a_bare_wait_another_kind_or_a_missing_or_own_task_still_refuses_the_stop(rig, on):
    refuse_the_push(rig)
    with_task(rig, "claimed")
    wait_on(rig, on)
    assert rig.stop().reason == TEMPLATE


def test_a_wait_that_has_ended_still_refuses_the_stop(rig):
    refuse_the_push(rig)
    with_task(rig, "claimed")
    wait_on(rig, {"kind": "task", "target": "t2"}, at=NOW - 120_000, until=NOW)
    assert rig.stop().reason == TEMPLATE


def test_a_wait_during_a_ledger_outage_still_refuses_the_stop(rig):
    rig.gate._ledger = lambda: DownLedger({})
    (rig.tree / "new").write_text("new\n")
    wait_on(rig, {"kind": "task", "target": "t2"})
    assert rig.stop().reason == TEMPLATE


@pytest.mark.parametrize("target", ["https://github.com/o/r/pull/7", "https://github.com/o/r/pull/8"])
def test_a_live_merge_wait_on_an_open_pull_request_lets_a_refused_push_stop(rig, target):
    from scripts.swarm.ledger_events import PullRequest

    rig.ledger.task["pr_url"] = "https://github.com/o/r/pull/7"
    theirs = refuse_the_push(rig)
    with_task(rig, "claimed")
    seen = []
    rig.gate._github = lambda url: seen.append(url) or PullRequest("OPEN", None, 1, False, True, queued=True)
    wait_on(rig, {"kind": "merge", "target": target})
    assert rig.stop().allowed
    assert seen == ["https://github.com/o/r/pull/7", target]
    assert rig.remote_head() == theirs


@pytest.mark.parametrize("state", ["MERGED", "CLOSED", None])
def test_a_merge_wait_on_a_pull_request_no_longer_open_still_refuses_the_stop(rig, state):
    from scripts.swarm.ledger_events import PullRequest

    refuse_the_push(rig)
    with_task(rig, "claimed")
    rig.gate._github = lambda url: PullRequest(state, None, 1, False, True) if state else None
    wait_on(rig, {"kind": "merge", "target": "https://github.com/o/r/pull/8"})
    assert rig.stop().reason == TEMPLATE


def test_a_merge_wait_never_holds_uncommitted_changes(rig):
    from scripts.swarm.ledger_events import PullRequest

    with_task(rig, "claimed")
    (rig.tree / "new").write_text("new\n")
    rig.gate._github = lambda url: PullRequest("OPEN", None, 1, False, True, queued=True)
    wait_on(rig, {"kind": "merge", "target": "https://github.com/o/r/pull/8"})
    assert rig.stop().reason == TEMPLATE


def test_a_pull_request_in_another_repo_does_not_answer_for_pushed_work_in_this_one(rig):
    rig.ledger.task["pr_url"] = "https://github.com/o/elsewhere/pull/3"
    rig.commit()
    decision = rig.stop()
    assert (decision.allowed, decision.reason) == (False, PROGRESS.format(swarm=SLUG))
    assert rig.remote_head()
    rig.ledger.task["pr_url"] = "https://github.com/O/R/pull/7"
    assert rig.stop().allowed


def test_pushed_work_with_an_origin_off_github_and_no_pull_request_is_still_refused(rig):
    git(rig.seed, "remote", "set-url", "origin", str(rig.origin))
    rig.commit()
    assert (rig.stop().allowed, rig.stop().reason) == (False, PROGRESS.format(swarm=SLUG))


def panic_on(rig: SimpleNamespace) -> None:
    from scripts.swarm import panic

    panic.engage(rig.store, SLUG, "test", False, (), NOW)


@pytest.mark.feature("panic-holds-only-its-swarm")
def test_another_swarms_panic_leaves_the_stop_hook_pushing(rig: SimpleNamespace) -> None:
    from scripts.swarm import panic

    panic.engage(rig.store, f"{SLUG}-other", "test", False, (), NOW)
    rig.ledger.task["pr_url"] = "https://github.com/o/r/pull/7"
    head = rig.commit()
    assert rig.stop().allowed
    assert rig.remote_head() == head


def test_fleet_panic_keeps_the_stop_hook_from_pushing_and_names_panic(rig: SimpleNamespace) -> None:
    panic_on(rig)
    rig.commit()
    decision = rig.stop()
    assert rig.remote_head() == ""
    assert (decision.allowed, decision.reason) == (False, f"{TEMPLATE} {PANIC_HELD.format(path=rig.tree)}")
    assert rig.ledger.comments == []


@pytest.mark.parametrize(
    "on",
    [
        None,
        {"kind": "checks", "target": "https://github.com/o/r/pull/7"},
        {"kind": "merge", "target": "https://github.com/o/r/pull/7"},
        {"kind": "task", "target": "t9"},
    ],
)
def test_any_live_declared_wait_lets_the_stop_pass_while_fleet_panic_holds(
    rig: SimpleNamespace, on: dict[str, str] | None
) -> None:
    panic_on(rig)
    rig.commit()
    wait_on(rig, on)
    assert rig.stop().allowed
    assert rig.remote_head() == ""
    assert rig.inbox() == []


def test_an_ended_wait_still_refuses_the_stop_while_fleet_panic_holds(rig: SimpleNamespace) -> None:
    panic_on(rig)
    rig.commit()
    wait_on(rig, None, at=NOW - 120_000, until=NOW)
    assert not rig.stop().allowed


def test_a_redis_error_reading_fleet_panic_reads_as_no_panic_so_the_hook_pushes(
    monkeypatch: pytest.MonkeyPatch, rig: SimpleNamespace
) -> None:
    from scripts.storage.errors import StoreError
    from scripts.swarm import panic

    def broken(store: object, slug: str) -> NoReturn:
        raise StoreError("down")

    monkeypatch.setattr(panic, "state", broken)
    rig.ledger.task["pr_url"] = "https://github.com/o/r/pull/7"
    head = rig.commit()
    assert rig.stop().allowed
    assert rig.remote_head() == head


RUNNING_URL = "https://github.com/o/r/pull/7"


def running_pull(**changes: object) -> object:
    from scripts.swarm.ledger_events import PullRequest

    fields = {"state": "OPEN", "merged_at": None, "pushed_at": 1, "red": False, "running": True, "started": True}
    return PullRequest(**{**fields, **changes})


def test_running_checks_let_unpushed_work_stop_without_a_push_and_name_the_checks(rig: SimpleNamespace) -> None:
    rig.ledger.task["pr_url"] = RUNNING_URL
    rig.commit()
    seen: list[str] = []
    rig.gate._github = lambda url: seen.append(url) or running_pull()
    decision = rig.stop()
    assert (decision.allowed, decision.reason) == (
        True,
        f"Checks still run on {RUNNING_URL} and none is red, so the stop hook did not push: a push now cancels them. "
        f"Wait with agentihooks swarm {SLUG} wait --on checks {RUNNING_URL}, then push once they resolve.",
    )
    assert seen == [RUNNING_URL]
    assert rig.remote_head() == ""
    assert rig.inbox() == []


def test_running_checks_still_demand_a_commit_of_uncommitted_work_without_a_push(rig: SimpleNamespace) -> None:
    rig.ledger.task["pr_url"] = RUNNING_URL
    rig.commit()
    (rig.tree / "new").write_text("new\n")
    rig.gate._github = lambda url: running_pull()
    assert rig.stop().reason == TEMPLATE
    assert rig.remote_head() == ""


@pytest.mark.parametrize(
    "changes",
    [
        {"running": False},
        {"red": True},
        {"state": "MERGED"},
        {"queued": True},
        {"started": False},
        {"head_red": True},
        {"mergeable": "CONFLICTING"},
    ],
)
def test_resolved_red_closed_queued_or_unstarted_checks_still_demand_the_push(
    rig: SimpleNamespace, changes: dict[str, object]
) -> None:
    refuse_the_push(rig)
    rig.gate._github = lambda url: running_pull(**changes)
    assert rig.stop().reason == TEMPLATE


@pytest.mark.feature("push-stop-unmarked-push")
def test_running_checks_on_a_pull_request_in_another_repo_still_demand_the_push(rig: SimpleNamespace) -> None:
    refuse_the_push(rig)
    rig.ledger.task["pr_url"] = "https://github.com/o/elsewhere/pull/3"
    rig.gate._github = lambda url: running_pull()
    assert rig.stop().reason == TEMPLATE


@pytest.mark.feature("declared-checks-wait-stop-push")
def test_a_declared_checks_wait_holds_publication_after_an_unavailable_first_view(rig: SimpleNamespace) -> None:
    from unittest.mock import patch

    from scripts.gates.one_push import OnePush

    rig.ledger.task.update(pr_url=RUNNING_URL, branch=BRANCH)
    rig.commit()
    wait_on(rig, {"kind": "checks", "target": RUNNING_URL})
    views = iter((None, running_pull()))
    rig.gate._github = lambda url: next(views)
    with patch("scripts.gates.push_stop.push", return_value=False) as publication:
        assert rig.stop().allowed
        publication.assert_not_called()
    assert rig.remote_head() == ""
    current = running_pull()
    gate = OnePush(
        ledger=lambda: SimpleNamespace(task=lambda swarm, task: rig.ledger.task),
        github=lambda url: current,
    )
    call = Call("Bash", {"command": f"git push origin {BRANCH}"}, cwd=str(rig.tree))
    assert not gate.decide(call, WHO, None).allowed
    current = running_pull(running=False)
    assert gate.decide(call, WHO, None).allowed


@pytest.mark.feature("declared-checks-wait-stop-push")
@pytest.mark.parametrize(
    "changes,target,until,dirty",
    [
        ({}, RUNNING_URL, NOW, False),
        ({}, "https://github.com/o/r/pull/999", NOW + 60_000, False),
        ({}, RUNNING_URL, NOW + 60_000, True),
        ({"missing": True}, RUNNING_URL, NOW + 60_000, False),
        ({"running": False}, RUNNING_URL, NOW + 60_000, False),
        ({"red": True}, RUNNING_URL, NOW + 60_000, False),
        ({"state": "CLOSED"}, RUNNING_URL, NOW + 60_000, False),
        ({"queued": True}, RUNNING_URL, NOW + 60_000, False),
        ({"started": False}, RUNNING_URL, NOW + 60_000, False),
        ({"head_red": True}, RUNNING_URL, NOW + 60_000, False),
        ({"mergeable": "CONFLICTING"}, RUNNING_URL, NOW + 60_000, False),
    ],
)
def test_a_declared_checks_wait_preserves_publication_and_commit_obligations(
    rig: SimpleNamespace, changes: dict[str, object], target: str, until: int, dirty: bool
) -> None:
    from unittest.mock import patch

    rig.ledger.task["pr_url"] = RUNNING_URL
    rig.commit()
    if dirty:
        (rig.tree / "dirty").write_text("uncommitted")
    wait_on(rig, {"kind": "checks", "target": target}, at=NOW - 60_000, until=until)
    pull = None if changes.get("missing") else running_pull(**changes)
    views = iter((None, pull, pull))
    rig.gate._github = lambda url: next(views)
    with patch("scripts.gates.push_stop.push", return_value=False) as publication:
        assert not rig.stop().allowed
        publication.assert_called_once()
    assert rig.remote_head() == ""


@pytest.mark.feature("reviewer-worker-gates")
@pytest.mark.parametrize("lane", ["eng", "ci", "review"])
def test_worker_lanes_cannot_stop_with_uncommitted_work(rig: Any, monkeypatch: pytest.MonkeyPatch, lane: str) -> None:
    monkeypatch.setattr("scripts.gates.push_stop.lane_of", lambda name: lane)
    rig.ledger.task["pr_url"] = "https://github.com/o/r/pull/7"
    (rig.tree / "readme").write_text("changed\n")
    decision = rig.stop(Who(name=ME, swarm=SLUG, lane=lane, task="t1"))
    assert (decision.allowed, decision.reason) == (False, TEMPLATE)


FIRST_PULL, SECOND_PULL = "https://github.com/o/r/pull/7", "https://github.com/o/other/pull/8"


@pytest.fixture
def second(rig: SimpleNamespace) -> Path:
    """The agent's clean worktree in a second repository with its own origin."""
    base = rig.root.parent
    origin, clone, tree = base / "other.git", base / "other", rig.root / "other" / BRANCH
    git(base, "init", "--bare", "-b", "dev", str(origin))
    git(base, "clone", str(origin), str(clone))
    git(clone, "commit", "--allow-empty", "-m", "seed")
    git(clone, "push", "origin", "HEAD:refs/heads/dev")
    git(clone, "fetch", "origin")
    git(clone, "worktree", "add", "-b", BRANCH, str(tree), "origin/dev")
    git(clone, "remote", "set-url", "--push", "origin", str(origin))
    git(clone, "remote", "set-url", "origin", "https://github.com/o/other.git")
    return tree


@pytest.fixture
def push_at(rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> Callable[..., str]:
    """Commits and pushes in a worktree as its agent does, at a second of the rig's clock git writes to the reflog."""

    def push(tree: Path, second: int, branch: str = BRANCH) -> str:
        monkeypatch.setenv("GIT_COMMITTER_DATE", f"@{second} +0000")
        git(tree, "commit", "--allow-empty", "-m", f"work at {second}")
        git(tree, "push", "origin", f"HEAD:refs/heads/{branch}")
        mark_at(rig, second)
        return git(tree, "rev-parse", "HEAD")

    return push


def mark_at(rig: SimpleNamespace, second: int) -> None:
    Progress(rig.store.redis, SLUG).outcome(ME, "pushed", second * 1000)


def line_at(rig: SimpleNamespace, second: int) -> None:
    rig.ledger.events.append({"by": ME, "at": second * 1000, "kind": "comment added"})


def tick_at(rig: SimpleNamespace, second: int, url: str, head: str) -> list[str]:
    rig.ledger.task["pr_url"] = url
    pull = SimpleNamespace(head=head)
    return heads_pass(rig.store.redis, SLUG, [rig.ledger.task], lambda _: pull, second * 1000)


@pytest.mark.feature("push-stop-dates-each-repository")
def test_a_mark_the_tick_rewrote_after_the_line_lets_a_clean_two_repository_stop_through(
    rig: SimpleNamespace, second: Path, push_at: Callable[..., str]
) -> None:
    first_head, second_head = push_at(rig.tree, 4_000), push_at(second, 4_010)
    line_at(rig, 4_020)
    assert tick_at(rig, 4_030, FIRST_PULL, first_head) == []
    assert tick_at(rig, 4_040, SECOND_PULL, second_head)
    assert Progress(rig.store.redis, SLUG).read(ME).outcome_at == 4_040_000
    decision = rig.stop()
    assert (decision.allowed, decision.reason) == (True, "")


@pytest.mark.feature("push-stop-dates-each-repository")
def test_a_push_after_the_line_in_the_second_repository_is_refused_until_a_new_line(
    rig: SimpleNamespace, second: Path, push_at: Callable[..., str]
) -> None:
    rig.ledger.task["pr_url"] = FIRST_PULL
    push_at(rig.tree, 4_000)
    line_at(rig, 4_020)
    push_at(second, 4_030)
    mark_at(rig, 4_040)
    decision = rig.stop()
    assert (decision.allowed, decision.reason) == (False, PROGRESS.format(swarm=SLUG))
    line_at(rig, 4_050)
    assert rig.stop().allowed


@pytest.mark.feature("push-stop-dates-each-repository")
@pytest.mark.parametrize("dirty", [0, 1])
def test_a_dirty_worktree_in_either_repository_refuses_the_stop(
    rig: SimpleNamespace, second: Path, push_at: Callable[..., str], dirty: int
) -> None:
    rig.ledger.task["pr_url"] = FIRST_PULL
    push_at(rig.tree, 4_000)
    push_at(second, 4_010)
    line_at(rig, 4_020)
    ((rig.tree, second)[dirty] / "dirty").write_text("uncommitted")
    decision = rig.stop()
    assert (decision.allowed, decision.reason) == (False, TEMPLATE)


@pytest.mark.feature("push-stop-dates-each-repository")
def test_a_late_mark_after_the_line_lets_a_clean_stop_in_one_repository_through(
    rig: SimpleNamespace, push_at: Callable[..., str]
) -> None:
    push_at(rig.tree, 4_000)
    line_at(rig, 4_020)
    mark_at(rig, 4_040)
    assert rig.stop().allowed


@pytest.mark.feature("push-stop-dates-each-repository")
def test_without_a_reflog_the_mark_alone_decides(rig: SimpleNamespace, push_at: Callable[..., str]) -> None:
    git(rig.seed, "config", "core.logAllRefUpdates", "false")
    push_at(rig.tree, 4_000)
    line_at(rig, 4_020)
    mark_at(rig, 4_040)
    assert rig.stop().reason == PROGRESS.format(swarm=SLUG)
    line_at(rig, 4_050)
    assert rig.stop().allowed


@pytest.mark.feature("push-stop-dates-each-repository")
def test_the_push_time_is_the_newest_reflog_entry_in_milliseconds_or_none(
    rig: SimpleNamespace, push_at: Callable[..., str]
) -> None:
    assert push_stop.pushed_at(rig.tree, BRANCH) is None
    push_at(rig.tree, 4_000)
    push_at(rig.tree, 4_010)
    assert push_stop.pushed_at(rig.tree, BRANCH) == 4_010_000
    git(rig.seed, "config", "core.logAllRefUpdates", "false")
    push_at(rig.tree, 4_020, PREDECESSOR)
    assert push_stop.pushed_at(rig.tree, PREDECESSOR) is None


@pytest.mark.feature("push-stop-dates-each-repository")
@pytest.mark.parametrize(("line", "allowed"), [(4_005, False), (4_020, True)])
def test_a_continuation_that_pushed_its_own_branch_is_dated_by_that_push(
    rig: SimpleNamespace, push_at: Callable[..., str], line: int, allowed: bool
) -> None:
    continuing(rig)
    rig.ledger.task["pr_url"] = SECOND_PULL
    push_at(rig.tree, 4_000, PREDECESSOR)
    push_at(rig.tree, 4_010)
    line_at(rig, line)
    mark_at(rig, 4_040)
    assert rig.stop().allowed is allowed


@pytest.mark.feature("push-stop-dates-each-repository")
def test_a_continuation_this_stop_pushes_to_the_retained_branch_still_owes_a_line(
    rig: SimpleNamespace, push_at: Callable[..., str], monkeypatch: pytest.MonkeyPatch
) -> None:
    continuing(rig)
    rig.ledger.task["pr_url"] = SECOND_PULL
    push_at(rig.tree, 4_000, PREDECESSOR)
    push_at(rig.tree, 4_010)
    line_at(rig, 4_020)
    head = rig.commit()
    monkeypatch.setenv("GIT_COMMITTER_DATE", "@4500 +0000")
    assert rig.stop().reason == PROGRESS.format(swarm=SLUG)
    assert remote(rig, PREDECESSOR) == head


@pytest.mark.feature("push-stop-unmarked-push")
@pytest.mark.parametrize("earlier", ["", "pushed", "pull request opened"])
def test_a_push_the_tick_has_not_marked_is_refused_until_a_line_follows_it(
    rig: SimpleNamespace, push_at: Callable[..., str], earlier: str
) -> None:
    progress = Progress(rig.store.redis, SLUG)
    push_at(rig.tree, 4_000)
    rig.store.redis.delete(progress.key(ME))
    if earlier:
        progress.outcome(ME, earlier, 3_980_000)
    line_at(rig, 3_990)
    decision = rig.stop()
    assert (decision.allowed, decision.reason) == (False, PROGRESS.format(swarm=SLUG))
    line_at(rig, 4_010)
    assert rig.stop().allowed


@pytest.mark.feature("push-stop-unmarked-push")
def test_an_unmarked_push_in_the_second_repository_is_refused_until_a_line_follows_it(
    rig: SimpleNamespace, second: Path, push_at: Callable[..., str]
) -> None:
    rig.ledger.task["pr_url"] = FIRST_PULL
    push_at(rig.tree, 4_000)
    line_at(rig, 4_010)
    push_at(second, 4_020)
    mark_at(rig, 4_000)
    decision = rig.stop()
    assert (decision.allowed, decision.reason) == (False, PROGRESS.format(swarm=SLUG))
    line_at(rig, 4_030)
    assert rig.stop().allowed


@pytest.mark.feature("push-stop-unmarked-push")
@pytest.mark.parametrize(
    ("mark", "line", "allowed"),
    [
        (0, 4_000_300, False),
        (0, 4_001_000, True),
        (4_000_400, 4_000_300, False),
        (4_000_400, 4_000_401, True),
        (4_040_000, 4_000_300, False),
        (4_040_000, 4_001_000, True),
    ],
)
def test_a_line_counts_from_the_mark_in_the_second_of_the_push_else_from_the_next_second(
    rig: SimpleNamespace, push_at: Callable[..., str], mark: int, line: int, allowed: bool
) -> None:
    push_at(rig.tree, 4_000)
    progress = Progress(rig.store.redis, SLUG)
    rig.store.redis.delete(progress.key(ME))
    if mark:
        progress.outcome(ME, "pushed", mark)
    rig.ledger.events.append({"by": ME, "at": line, "kind": "comment added"})
    assert rig.stop().allowed is allowed


@pytest.mark.feature("push-stop-unmarked-push")
def test_a_fetch_that_moves_the_branch_after_the_line_is_no_push(
    rig: SimpleNamespace, push_at: Callable[..., str], monkeypatch: pytest.MonkeyPatch
) -> None:
    push_at(rig.tree, 4_000)
    line_at(rig, 4_010)
    other = rig.root.parent / "elsewhere"
    git(rig.root.parent, "clone", "-b", BRANCH, str(rig.origin), str(other))
    monkeypatch.setenv("GIT_COMMITTER_DATE", "@4020 +0000")
    git(other, "commit", "--allow-empty", "-m", "theirs")
    git(other, "push", "origin", f"HEAD:refs/heads/{BRANCH}")
    git(rig.tree, "fetch", str(rig.origin), f"refs/heads/{BRANCH}:refs/remotes/origin/{BRANCH}")
    assert git(rig.tree, "rev-parse", f"origin/{BRANCH}") == git(other, "rev-parse", "HEAD")
    assert rig.stop().allowed
