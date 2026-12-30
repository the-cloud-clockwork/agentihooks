import time
from collections.abc import Sequence
from typing import Any

import pytest

from hooks.classifier import Answer, ClassifierUnavailable, DecisionResult
from scripts.swarm import ledger_client, priority_sweep
from scripts.swarm.ledger_events import PullRequest
from scripts.swarm.store import RedisStore, SwarmError
from scripts.swarm_ledger.api import schemas
from scripts.tick.steps import budgets
from tests.doctor.test_doctor_cli import FileLedger, core, new_ledger, state

SLUG = "prio-sweep"
ASK = "Pick the port for the demo server."


@pytest.fixture
def env(monkeypatch, tmp_path):
    from tests.store_double import StoreDouble

    monkeypatch.setattr(core, "LEDGER_DIR", tmp_path)
    monkeypatch.setenv("LEDGER_DIR", str(tmp_path))
    content = {
        "title": "Sweep",
        "overview": "o",
        "phases": [{"title": "Build", "description": "d"}],
        "questions": [{"text": "Which database should the demo use?"}],
        "followups": [{"text": "Pick a port for the demo"}],
    }
    assert new_ledger.create(SLUG, content)
    ledger = FileLedger()
    ledger.add_task(SLUG, {"task": "t1", "title": "Ship the demo", "lane": "eng"}, "init-swarm")
    return RedisStore(StoreDouble()), ledger


class Judge:
    def __init__(self, yes=0.9, error=None):
        self.yes, self.error, self.asked = yes, error, []

    def __call__(self, state, questions, *, purpose):
        self.asked.append((state, questions, purpose))
        if self.error:
            raise self.error
        return DecisionResult({name: Answer("noul", noul=self.yes) for name in questions}, "stub")


def no_github(url):
    raise AssertionError(f"no pull request lookup expected for {url}")


def run(env, judge=None, github=no_github):
    store, ledger = env
    return priority_sweep.priority_pass(store, SLUG, state(SLUG), ledger, judge=judge or Judge(), github=github)


def item(name):
    return f"{name}/{state(SLUG)[name][0]['id']}"


def raise_priority(env, path, text=ASK):
    env[1].priority(SLUG, path, text)


def priorities():
    return {p["item"]: p for p in state(SLUG)["priorities"]}


def cleared(path):
    return [e for e in state(SLUG)["_meta"]["events"] if e["kind"] == "priority cleared" and e["target"] == path]


def operator_comment(path, text, cid="c-op"):
    core.sync(SLUG, ops=[{"op": "add", "id": cid, "thread": f"{path}/comments", "text": text}])


def agent_comment(path, text, by="engineer@sw-0001", cid="c-ag"):
    core.sync(SLUG, ops=[{"op": "add", "id": cid, "by": by, "thread": f"{path}/comments", "text": text}])


def test_sweep_clears_a_priority_whose_follow_up_is_done(env):
    path = item("followups")
    raise_priority(env, path)
    core.sync(SLUG, ops=[{"op": "set", "id": "s", "by": "boss", "path": f"{path}/done", "value": True}])
    actions = run(env)
    assert path not in priorities()
    assert [e["reason"] for e in cleared(path)] == ["its item is done"]
    assert cleared(path)[0]["by"] == "swarm"
    assert actions == [f"cleared the priority on {path}: its item is done"]


def test_sweep_clears_a_priority_whose_task_is_done(env):
    raise_priority(env, "tasks/t1")
    env[1].update_task(SLUG, "t1", {"state": "done"})
    run(env)
    assert [e["reason"] for e in cleared("tasks/t1")] == ["its item is done"]


def test_sweep_clears_a_priority_whose_item_is_out_of_scope(env):
    path = item("phases")
    raise_priority(env, path)
    core.sync(SLUG, ops=[{"op": "set", "id": "s", "by": "boss", "path": f"{path}/out_of_scope", "value": True}])
    run(env)
    assert [e["reason"] for e in cleared(path)] == ["its item is out of scope"]


def test_sweep_clears_a_priority_whose_pull_request_merged(env):
    url = "https://github.com/o/r/pull/1"
    raise_priority(env, "tasks/t1")
    env[1].update_task(SLUG, "t1", {"state": "pr", "pr_url": url})
    seen = []

    def github(asked):
        seen.append(asked)
        return PullRequest("MERGED", 1, 1, False)

    run(env, github=github)
    assert seen == [url]
    assert [e["reason"] for e in cleared("tasks/t1")] == ["its pull request merged"]


@pytest.mark.parametrize("found", [None, PullRequest("OPEN", None, 1, False)])
def test_sweep_keeps_a_priority_whose_pull_request_is_not_merged(env, found):
    raise_priority(env, "tasks/t1")
    env[1].update_task(SLUG, "t1", {"state": "pr", "pr_url": "https://github.com/o/r/pull/1"})
    run(env, github=lambda url: found)
    assert "tasks/t1" in priorities()


def test_sweep_keeps_open_items_and_leaves_derived_rows_to_the_ledger(env):
    raise_priority(env, item("followups"))
    raise_priority(env, "tasks/t1")
    before = priorities()
    assert before[item("questions")].get("derived")
    assert run(env) == []
    assert priorities() == before


def test_sweep_clears_a_priority_whose_item_is_gone():
    row = {"id": "p1", "item": "tasks/t9", "text": ASK, "by": "swarm", "at": 1}
    assert list(priority_sweep.sweep({"tasks": []}, [row], no_github)) == [(row, "its item is gone")]


def test_first_pass_only_sets_the_cursor(env):
    path = item("followups")
    raise_priority(env, path)
    operator_comment(path, "Use port nine thousand.")
    judge = Judge()
    run(env, judge)
    assert judge.asked == []
    assert path in priorities()


def test_operator_comment_that_resolves_a_follow_up_clears_it_and_marks_it_done(env):
    path = item("followups")
    raise_priority(env, path)
    run(env)
    operator_comment(path, "Use port nine thousand.")
    judge = Judge(yes=0.91)
    actions = run(env, judge)
    assert path not in priorities()
    followup = state(SLUG)["followups"][0]
    assert followup["done"] is True
    reason = "the classifier judged that the comment from the operator resolves it, at probability 0.91"
    assert [e["reason"] for e in cleared(path)] == [reason]
    assert followup["comments"][-1]["by"] == "swarm"
    assert followup["comments"][-1]["text"] == f"Priority cleared by the swarm: {reason}."
    assert actions == [f"cleared the priority on {path}: {reason}"]
    (asked_state, questions, purpose) = judge.asked[0]
    assert purpose == priority_sweep.PURPOSE
    assert asked_state["priority"] == ASK
    assert asked_state["write"] == {"by": "the operator", "kind": "comment", "text": "Use port nine thousand."}
    assert asked_state["item"] == "Pick a port for the demo"
    (question,) = questions.values()
    assert "Pick a port for the demo" in question.instructions and ASK in question.instructions


def test_a_cleared_blocked_task_priority_stays_cleared_after_the_swarm_comment(env):
    env[1].update_task(SLUG, "t1", {"state": "blocked"})
    agent_comment("tasks/t1", "Waiting on the port choice.", cid="c-why")
    assert priorities()["tasks/t1"]["derived"] is True
    run(env)
    agent_comment("tasks/t1", "The port is set to nine thousand, nothing waits now.", cid="c-done")
    reason = "the classifier judged that the comment from an agent resolves it, at probability 0.90"
    assert run(env, Judge(yes=0.9)) == [f"cleared the priority on tasks/t1: {reason}"]
    assert state(SLUG)["tasks"][0]["comments"][-1]["text"] == f"Priority cleared by the swarm: {reason}."
    assert "tasks/t1" not in priorities()


def test_a_no_leaves_the_priority(env):
    path = item("followups")
    raise_priority(env, path)
    run(env)
    operator_comment(path, "Still thinking about it.")
    judge = Judge(yes=0.2)
    assert run(env, judge) == []
    assert path in priorities()
    assert len(judge.asked) == 1
    assert not state(SLUG)["followups"][0].get("done")


def test_a_down_classifier_leaves_the_priority(env):
    path = item("followups")
    raise_priority(env, path)
    run(env)
    operator_comment(path, "Use port nine thousand.")
    assert run(env, Judge(error=ClassifierUnavailable("down"))) == []
    assert path in priorities()


def test_operator_comment_on_a_question_is_recorded_as_its_answer(env):
    path = item("questions")
    assert priorities()[path].get("derived")
    run(env)
    operator_comment(path, "Use the small database.")
    run(env)
    question = state(SLUG)["questions"][0]
    assert [(a["by"], a["text"]) for a in question["answers"]] == [("operator", "Use the small database.")]
    assert path not in priorities()
    assert len(cleared(path)) == 1


def test_agent_comment_on_a_question_is_not_its_answer_and_leaves_its_priority(env):
    path = item("questions")
    run(env)
    agent_comment(path, "The operator chose the small database in chat.")
    judge = Judge(yes=1.0)
    assert run(env, judge) == []
    assert judge.asked == []
    assert state(SLUG)["questions"][0]["answers"] == []
    assert path in priorities()


APPROVE = "Please approve the merge of the demo, its checks are green."


def await_approval(env):
    env[1].update_task(SLUG, "t1", {"state": "pr", "pr_url": "https://github.com/o/r/pull/1", "awaiting": "approval"})
    assert priorities()["tasks/t1"]["text"].startswith("Approve the merge")
    run(env)


def flag_for_operator(env):
    path = item("followups")
    core.sync(SLUG, ops=[{"op": "set", "id": "s", "by": "boss", "path": f"{path}/needs_operator", "value": True}])
    assert priorities()[path]["text"].startswith("Decide")
    run(env)
    return path


def test_an_agent_comment_asking_for_the_approval_never_clears_it(env):
    await_approval(env)
    agent_comment("tasks/t1", APPROVE)
    judge = Judge(yes=1.0)
    assert run(env, judge) == []
    assert judge.asked == []
    assert "tasks/t1" in priorities()
    assert cleared("tasks/t1") == []


def test_an_agent_chat_line_naming_an_approval_is_refused_and_never_clears_it(env):
    await_approval(env)
    with pytest.raises(SwarmError):
        env[1].say(SLUG, "Approval for t1 is in, merging now.", by="engineer@sw-0001")
    judge = Judge(yes=1.0)
    assert run(env, judge) == []
    assert judge.asked == []
    assert "tasks/t1" in priorities()


def test_an_agent_comment_never_clears_a_follow_up_flagged_for_the_operator(env):
    path = flag_for_operator(env)
    agent_comment(path, "The operator decided this one already.", by="master@sw-0001")
    judge = Judge(yes=1.0)
    assert run(env, judge) == []
    assert judge.asked == []
    assert path in priorities()
    assert not state(SLUG)["followups"][0].get("done")


def test_an_operator_comment_clears_a_merge_approval(env):
    await_approval(env)
    operator_comment("tasks/t1", "Approved, merge it.")
    judge = Judge(yes=0.95)
    run(env, judge)
    assert judge.asked[0][0]["write"]["by"] == "the operator"
    assert "tasks/t1" not in priorities()
    assert len(cleared("tasks/t1")) == 1


@pytest.mark.feature("hold-scope-pending-pull-request-checks")
def test_a_master_relay_with_a_verified_operator_quote_clears_a_merge_approval(
    env: tuple[RedisStore, FileLedger],
) -> None:
    from hooks.context import operator_words

    master = "master@sw-0001"
    core.sync(SLUG, ops=[{"op": "join", "id": "j-m", "by": master, "role": "orchestrator"}])
    operator_words.record(master, "yes approve the demo merge")
    await_approval(env)
    relay = {"op": "relay", "id": "rl-1", "by": master, "item": "tasks/t1", "text": "Approved, merge it."}
    core.sync(SLUG, ops=[relay | {"quote": "approve the demo merge"}])
    judge = Judge(yes=0.95)
    run(env, judge)
    assert judge.asked == []
    assert "tasks/t1" in priorities()
    pending = state(SLUG)["tasks"][0]["pending_comments"]
    assert pending["rl-1"]["text"] == "Approved, merge it."
    env[1].update_task(SLUG, "t1", {"pending_comments": {}}, if_match={"pending_comments": pending})
    run(env, judge)
    assert judge.asked[0][0]["write"]["by"] == "the operator"
    assert "tasks/t1" not in priorities()
    assert len(cleared("tasks/t1")) == 1


@pytest.mark.parametrize(
    "path, item, decides",
    [
        ("questions/q1", {}, True),
        ("tasks/t1", {"state": "pr", "awaiting": "approval"}, True),
        ("tasks/t1", {"state": "pr", "awaiting": "checks"}, False),
        ("tasks/t1", {"state": "blocked"}, False),
        ("followups/f1", {"needs_operator": True}, True),
        ("followups/f1", {}, False),
        ("phases/p1", {"review": {"escalated": True}}, False),
        ("phases/p1", {}, False),
    ],
)
def test_only_operator_decisions_refuse_an_agents_write(path, item, decides):
    row = {"item": path}
    doc = {path.split("/")[0]: [{"id": path.split("/")[1], **item}]}
    assert priority_sweep._operator_decides(path, item) is decides
    assert priority_sweep._counts(doc, row, priority_sweep.Write("eng-1@sw", "comment", path, "x")) is not decides
    assert priority_sweep._counts(doc, row, priority_sweep.Write("operator", "comment", path, "x")) is True


@pytest.mark.parametrize(
    "by, handed, operator_only",
    [
        ("dispatcher@a1b2c3-0001", True, True),
        ("master@a1b2c3-0001", False, True),
        ("engineer@a1b2c3-0001", False, False),
        ("dispatcher", False, False),
        ("ledger", False, False),
        (None, False, False),
    ],
)
def test_a_priority_a_dispatcher_handed_to_the_operator_counts_only_his_writes(by, handed, operator_only):
    path = "tasks/t1"
    row = {"item": path, "by": by}
    doc = {"tasks": [{"id": "t1", "state": "blocked"}]}
    assert priority_sweep.handed(row) is handed
    for agent in ("dispatcher@a1b2c3-0001", "eng-1@sw"):
        assert priority_sweep._counts(doc, row, priority_sweep.Write(agent, "comment", path, "x")) is not operator_only
    assert priority_sweep._counts(doc, row, priority_sweep.Write("operator", "comment", path, "x")) is True


def test_operator_only_covers_handed_rows_and_operator_decisions():
    empty = {"questions": [], "followups": [], "tasks": []}
    assert priority_sweep.operator_only(empty, {"item": "questions/q1"}) is True
    assert priority_sweep.operator_only(empty, {"item": "followups/f1"}) is False
    assert priority_sweep.operator_only(empty, {"item": "tasks/t1", "by": "dispatcher@a1b2c3-0001"}) is True
    approval = {"tasks": [{"id": "t1", "awaiting": "approval"}]}
    assert priority_sweep.operator_only(approval, {"item": "tasks/t1", "by": "master@a1b2c3-0001"}) is True


@pytest.mark.parametrize("raiser", ["master@a1b2c3-0001", "dispatcher@a1b2c3-0001"])
@pytest.mark.parametrize("writer", ["master@a1b2c3-0001", "engineer@a1b2c3-0823"])
@pytest.mark.parametrize("kind", ["comment added", "message added"])
def test_agent_evidence_never_resolves_a_priority_raised_for_the_operator(raiser, writer, kind):
    text = "Operator acceptance is still required before merge or installation."
    priority = row("tasks/t1") | {"by": raiser, "text": "Accept the shorter reminder wording proposal?"}
    event = write(1, "tasks/t1" if kind == "comment added" else "chat", text, by=writer, kind=kind)
    if kind == "message added":
        event["text"] = f"tasks/t1: {text}"
    judge = Judge(yes=0.83)
    actions, calls = dict_pass([priority], [event], judge, tasks=[{"id": "t1", "state": "blocked"}])
    assert actions == []
    assert calls == []
    assert judge.asked == []


@pytest.mark.parametrize("raiser", ["master@a1b2c3-0001", "dispatcher@a1b2c3-0001"])
@pytest.mark.parametrize("yes, resolves", [(0.95, True), (0.05, False)])
def test_operator_answer_to_a_raised_priority_still_needs_the_classifier(raiser, yes, resolves):
    priority = row("tasks/t1") | {"by": raiser}
    judge = Judge(yes=yes)
    actions, calls = dict_pass(
        [priority], [write(1, "tasks/t1", "Approved, merge it.")], judge, tasks=[{"id": "t1", "state": "blocked"}]
    )
    assert bool(actions) is resolves
    assert bool(calls) is resolves
    assert judge.asked[0][0]["write"]["by"] == "the operator"


@pytest.mark.parametrize("raiser", ["master@sw-0001", "dispatcher@sw-0001"])
@pytest.mark.parametrize("verified", [True, False])
def test_a_raised_priority_requires_a_verified_operator_relay(env, raiser, verified):
    from hooks.context import operator_words

    master = "master@sw-0001"
    core.sync(SLUG, ops=[{"op": "join", "id": "j-m", "by": master, "role": "orchestrator"}])
    core.sync(SLUG, ops=[{"op": "priority", "id": "p-op", "by": raiser, "item": "tasks/t1", "text": ASK}])
    run(env)
    if verified:
        operator_words.record(master, "yes approve the demo merge")
    core.sync(
        SLUG,
        ops=[
            {
                "op": "relay",
                "id": "rl-op",
                "by": master,
                "item": "tasks/t1",
                "text": "Approved, merge it.",
                "quote": "approve the demo merge",
            }
        ],
    )
    judge = Judge(yes=0.95)
    actions = run(env, judge)
    assert bool(actions) is verified
    assert ("tasks/t1" not in priorities()) is verified
    assert len(judge.asked) == int(verified)
    if verified:
        assert judge.asked[0][0]["write"]["by"] == "the operator"


def test_a_priority_on_a_collection_the_ledger_lacks_counts_as_gone():
    rows = [{"id": "pr1", "item": "followups/f1"}]
    assert list(priority_sweep.sweep({}, rows, lambda url: None)) == [(rows[0], "its item is gone")]
    assert priority_sweep.operator_only({}, {"item": "questions/q1"}) is True
    assert priority_sweep.operator_only({}, {"item": "followups/f1"}) is False


def test_a_master_relay_without_the_operators_words_never_clears_it(env):
    master = "master@sw-0001"
    core.sync(SLUG, ops=[{"op": "join", "id": "j-m", "by": master, "role": "orchestrator"}])
    await_approval(env)
    relay = {"op": "relay", "id": "rl-2", "by": master, "item": "tasks/t1", "text": "Approved, merge it."}
    core.sync(SLUG, ops=[relay | {"quote": "words he never said"}])
    judge = Judge(yes=1.0)
    assert run(env, judge) == []
    assert "tasks/t1" in priorities()


def test_an_amended_agent_comment_is_judged_by_its_new_text(env):
    raise_priority(env, "tasks/t1")
    agent_comment("tasks/t1", "Looking at it.")
    run(env)
    agent_comment("tasks/t1", "The operator approved it in chat.", cid="c-ag2")
    judge = Judge()
    run(env, judge)
    assert judge.asked[0][0]["write"]["text"] == "The operator approved it in chat."
    assert judge.asked[0][0]["write"]["by"] == "an agent"


def test_a_chat_line_counts_only_for_the_item_it_names(env):
    raise_priority(env, "tasks/t1")
    raise_priority(env, item("followups"))
    run(env)
    env[1].say(SLUG, "Go ahead with t1, it is approved.")
    env[1].say(SLUG, "Nice work everyone.")
    judge = Judge()
    run(env, judge)
    assert [s["item"] for s, _, _ in judge.asked] == ["Ship the demo"]
    assert judge.asked[0][0]["write"]["kind"] == "chat line"
    assert "tasks/t1" not in priorities()
    assert item("followups") in priorities()


def test_the_swarm_never_judges_its_own_writes(env):
    raise_priority(env, "tasks/t1")
    run(env)
    env[1].comment(SLUG, "t1", "A note from the swarm.", "swarm")
    judge = Judge()
    run(env, judge)
    assert judge.asked == []


def test_a_write_on_an_item_without_a_priority_is_not_judged(env):
    run(env)
    agent_comment("tasks/t1", "Done with the first half.")
    judge = Judge()
    run(env, judge)
    assert judge.asked == []


def test_run_tick_runs_the_priority_pass(env, monkeypatch):
    from scripts.swarm import cli as swarm_cli
    from tests.swarm.test_delivery import FakeHerdr
    from tests.swarm.test_tick import FakeRuntime

    store, ledger = env
    from tests.conftest import patch_swarm_store_connect

    monkeypatch.setattr(swarm_cli, "connect", lambda: store)
    patch_swarm_store_connect(monkeypatch, store)
    monkeypatch.setattr(swarm_cli, "LedgerClient", FileLedger)
    monkeypatch.setattr(swarm_cli, "HerdrRuntime", FakeRuntime)
    monkeypatch.setattr(swarm_cli.timer, "ensure", lambda binary: True)
    assert swarm_cli.main([SLUG, "create", "--repo", "/repo", "--max-eng-agents", "0"]) == 0
    path = item("followups")
    raise_priority(env, path)
    core.sync(SLUG, ops=[{"op": "set", "id": "s", "by": "boss", "path": f"{path}/done", "value": True}])
    actions = swarm_cli.run_tick(store, SLUG, ledger, FakeRuntime(), FakeHerdr({}))
    assert f"cleared the priority on {path}: its item is done" in actions
    assert path not in priorities()


class Recorder:
    def __init__(self):
        self.calls = []

    def __getattr__(self, name):
        answer = set() if name == "clear_priorities" else None
        return lambda *args: self.calls.append((name, *args)) or answer


def row(item, at=1, derived=False, rid=None):
    return {"id": rid or f"p-{item}", "item": item, "text": ASK, "by": "swarm", "at": at, "derived": derived}


def write(rev, target, text=None, kind="comment added", by="operator", at=10, wid="c1"):
    event = {"rev": rev, "at": at, "by": by, "kind": kind, "target": target, "id": wid}
    return event if text is None else {**event, "text": text}


def dict_pass(rows, events=(), judge=None, github=no_github, **lists):
    from tests.store_double import StoreDouble

    store = RedisStore(StoreDouble())
    store.redis.set(store.key("d", priority_sweep.CURSOR), 0)
    doc = {"phases": [], "questions": [], "followups": [], "tasks": [], **lists}
    doc["_meta"] = {"rev": 99, "events": list(events)}
    if rows is not None:
        doc["priorities"] = rows
    ledger = Recorder()
    actions = priority_pass_on(store, doc, ledger, judge or Judge(), github)
    return actions, ledger.calls


def priority_pass_on(store, doc, ledger, judge, github):
    return priority_sweep.priority_pass(store, "d", doc, ledger, judge=judge, github=github)


def asked_texts(judge):
    return [(s["item"], s["write"]["text"]) for s, _, _ in judge.asked]


def test_a_doc_without_priorities_clears_nothing():
    assert dict_pass(None, [write(1, "tasks/t1", "Done.")]) == ([], [])


def test_the_sweep_leaves_a_derived_row_to_the_ledger():
    actions, _ = dict_pass([row("tasks/t1", derived=True)], tasks=[{"id": "t1", "done": True}])
    assert actions == []


def test_a_task_in_state_done_is_done_without_its_flag():
    _, calls = dict_pass([row("tasks/t1")], tasks=[{"id": "t1", "state": "done"}])
    assert calls == [("clear_priorities", "d", [("p-tasks/t1", "its item is done")])]


def test_a_claimed_task_with_a_pull_request_is_not_looked_up():
    actions, _ = dict_pass([row("tasks/t1")], tasks=[{"id": "t1", "state": "claimed", "pr_url": "u"}])
    assert actions == []


def test_a_swept_priority_is_not_judged_in_the_same_pass():
    judge = Judge()
    tasks = [{"id": "t1", "title": "Ship", "done": True, "comments": []}]
    actions, _ = dict_pass([row("tasks/t1")], [write(1, "tasks/t1", "Shipped.")], judge, tasks=tasks)
    assert judge.asked == []
    assert actions == ["cleared the priority on tasks/t1: its item is done"]


def test_one_text_is_judged_once_and_later_items_still_are():
    judge = Judge(yes=0.1)
    followups = [{"id": "f1", "text": "Pick a port", "comments": [{"id": "c1", "text": "Port nine."}]}]
    tasks = [{"id": "t1", "title": "Ship", "comments": []}]
    events = [
        write(1, "followups/f1", "Port nine."),
        write(2, "followups/f1", kind="comment edited"),
        write(3, "tasks/t1", "Ship it."),
    ]
    dict_pass([row("followups/f1"), row("tasks/t1")], events, judge, followups=followups, tasks=tasks)
    assert asked_texts(judge) == [("Pick a port", "Port nine."), ("Ship", "Ship it.")]


def test_a_cleared_priority_is_not_judged_again_in_the_same_pass():
    judge = Judge()
    tasks = [{"id": "t1", "title": "Ship", "comments": []}]
    events = [write(1, "tasks/t1", "Ship it."), write(2, "tasks/t1", "Really, ship it.")]
    _, calls = dict_pass([row("tasks/t1")], events, judge, tasks=tasks)
    assert asked_texts(judge) == [("Ship", "Ship it.")]
    assert [c[0] for c in calls] == ["clear_priority", "comment_item"]


def test_an_even_answer_counts_as_a_yes():
    actions, _ = dict_pass([row("tasks/t1")], [write(1, "tasks/t1", "Go.")], Judge(yes=0.5), tasks=[{"id": "t1"}])
    assert actions == [
        "cleared the priority on tasks/t1: the classifier judged that the comment from the operator resolves it, "
        "at probability 0.50"
    ]


def test_events_that_are_not_writes_or_carry_no_text_are_skipped():
    judge = Judge(yes=0.1)
    tasks = [{"id": "t1", "title": "Ship", "comments": []}]
    events = [
        {"rev": 1, "at": 10, "by": "engineer@sw-0001", "kind": "joined", "target": ""},
        write(2, "tasks/t1", kind="comment edited", wid="missing"),
        write(3, "tasks/t1", "Ship it."),
    ]
    dict_pass([row("tasks/t1")], events, judge, tasks=tasks)
    assert asked_texts(judge) == [("Ship", "Ship it.")]


@pytest.mark.parametrize("raised, judged", [(10, True), (11, False)])
def test_a_write_counts_only_from_the_moment_its_priority_was_raised(raised, judged):
    judge = Judge(yes=0.1)
    dict_pass([row("tasks/t1", at=raised)], [write(1, "tasks/t1", "Go.", at=10)], judge, tasks=[{"id": "t1"}])
    assert bool(judge.asked) is judged


def test_an_edit_on_a_gone_item_is_skipped():
    judge = Judge()
    dict_pass([row("tasks/t9", derived=True)], [write(1, "tasks/t9", kind="comment edited")], judge)
    assert judge.asked == []


def test_an_edited_answer_is_judged_by_its_new_text():
    judge = Judge(yes=0.1)
    questions = [{"id": "q1", "text": "Which?", "comments": [], "answers": [{"id": "a1", "text": "The small one."}]}]
    event = write(1, "questions/q1", kind="answer edited", wid="a1")
    dict_pass([row("questions/q1", derived=True)], [event], judge, questions=questions)
    assert asked_texts(judge) == [("Which?", "The small one.")]
    assert judge.asked[0][0]["write"]["kind"] == "answer"


def test_the_question_names_both_outcomes():
    judge = Judge(yes=0.1)
    dict_pass([row("tasks/t1")], [write(1, "tasks/t1", "Go.")], judge, tasks=[{"id": "t1"}])
    (question,) = judge.asked[0][1].values()
    assert question.criteria() == {
        "true": "the write resolves what the priority asks",
        "false": "the priority still waits",
    }


def test_the_pass_keeps_its_own_cursor(env):
    store, _ = env
    run(env)
    assert store.redis.get(store.key(SLUG, "priority-cursor")) == str(state(SLUG)["_meta"]["rev"])


class TimedLedger(ledger_client.LedgerClient):
    """A ledger client whose every write costs one round trip of ``ROUND_TRIP_S`` and is recorded."""

    ROUND_TRIP_S = 0.01

    def __init__(self) -> None:
        super().__init__()
        self.writes: list[list[dict]] = []

    def _call(self, slug: str, ops: list[dict] | None = None) -> dict:
        time.sleep(self.ROUND_TRIP_S)
        self.writes.append(list(ops or []))
        return {}


@pytest.mark.wall_clock
@pytest.mark.feature("priorities-sweep-budget")
def test_a_thousand_stale_priorities_clear_inside_the_step_floor() -> None:
    from tests.store_double import StoreDouble

    count = 1000
    store = RedisStore(StoreDouble())
    store.redis.set(store.key("d", priority_sweep.CURSOR), 0)
    tasks = [{"id": f"t{n}", "state": "done"} for n in range(count)]
    doc = {"tasks": tasks, "priorities": [row(f"tasks/t{n}") for n in range(count)], "_meta": {"rev": 1, "events": []}}
    ledger = TimedLedger()
    started = time.monotonic()
    actions = priority_sweep.priority_pass(store, "d", doc, ledger, judge=Judge(), github=no_github)
    wall = time.monotonic() - started
    assert len(actions) == count
    assert sorted(op["target"] for ops in ledger.writes for op in ops) == sorted(f"p-tasks/t{n}" for n in range(count))
    assert wall < budgets.FLOORS["priorities sweep"].floor_s
    assert len(ledger.writes) <= -(-count // ledger_client.OPS_LIMIT)


class LimitedLedger(TimedLedger):
    """A timed ledger that refuses, as the server does, a write its request schema refuses."""

    def _call(self, slug: str, ops: list[dict] | None = None) -> dict:
        schemas.validate(schemas.MUTATION, {"operation_id": "sweep", "ops": ops or [], "guards": {}})
        return super()._call(slug, ops)


@pytest.mark.feature("priorities-sweep-budget")
@pytest.mark.parametrize(("count", "writes"), [(101, [100, 1]), (250, [100, 100, 50])])
def test_a_sweep_of_any_size_clears_every_stale_priority_in_writes_the_ledger_takes(
    count: int, writes: list[int]
) -> None:
    from tests.store_double import StoreDouble

    store = RedisStore(StoreDouble())
    store.redis.set(store.key("d", priority_sweep.CURSOR), 0)
    tasks = [{"id": f"t{n}", "state": "done"} for n in range(count)]
    doc = {"tasks": tasks, "priorities": [row(f"tasks/t{n}") for n in range(count)], "_meta": {"rev": 1, "events": []}}
    ledger = LimitedLedger()
    actions = priority_sweep.priority_pass(store, "d", doc, ledger, judge=Judge(), github=no_github)
    assert len(actions) == count
    assert [op["target"] for ops in ledger.writes for op in ops] == [f"p-tasks/t{n}" for n in range(count)]
    assert [len(ops) for ops in ledger.writes] == writes


@pytest.mark.feature("priorities-sweep-budget")
def test_the_sweep_clears_its_stale_priorities_in_one_batch() -> None:
    tasks = [{"id": "t1", "state": "done"}, {"id": "t2", "done": True}]
    _, calls = dict_pass([row("tasks/t1"), row("tasks/t2")], tasks=tasks)
    assert calls == [
        ("clear_priorities", "d", [("p-tasks/t1", "its item is done"), ("p-tasks/t2", "its item is done")])
    ]


class RefusingLedger(ledger_client.LedgerClient):
    """A ledger client whose server refuses to clear ``refused`` and takes every other operation of a write."""

    def __init__(self, refused: str) -> None:
        super().__init__()
        self.refused = refused
        self.asked: list[str] = []
        self.other: list[str] = []

    def _call(self, slug: str, ops: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        clears = [op for op in ops or [] if op["op"] == "priority_clear"]
        self.asked += [op["target"] for op in clears]
        self.other += [op.get("thread") or op["path"] for op in ops or [] if op not in clears]
        rejected = [op["id"] for op in clears if op["target"] == self.refused]
        if rejected:
            error = ledger_client.LedgerRefused(f"ledger {slug} refused: nothing waits there")
            error.rejected = rejected
            raise error
        return {}


def refusing_pass(
    ledger: ledger_client.LedgerClient, events: Sequence[dict[str, Any]] = (), **lists: list[dict[str, Any]]
) -> list[str]:
    from tests.store_double import StoreDouble

    store = RedisStore(StoreDouble())
    store.redis.set(store.key("d", priority_sweep.CURSOR), 0)
    rows = [row(f"{name}/{found['id']}") for name, items in lists.items() for found in items]
    doc = {**lists, "priorities": rows, "_meta": {"rev": 99, "events": list(events)}}
    return priority_pass_on(store, doc, ledger, Judge(), no_github)


@pytest.mark.feature("priorities-sweep-past-refusal")
def test_the_sweep_goes_on_after_a_refused_entry_and_tries_it_again_next_pass(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(ledger_client, "OPS_LIMIT", 1)
    ledger = RefusingLedger("p-tasks/t1")
    tasks = [{"id": name, "state": "done"} for name in ("t1", "t2", "t3")]
    told = [f"cleared the priority on tasks/{name}: its item is done" for name in ("t2", "t3")]
    assert refusing_pass(ledger, tasks=tasks) == told
    assert ledger.asked == ["p-tasks/t1", "p-tasks/t2", "p-tasks/t3"]
    assert capsys.readouterr().err.count("p-tasks/t1") == 1
    assert refusing_pass(ledger, tasks=tasks[:1]) == []
    assert ledger.asked[3:] == ["p-tasks/t1"]


@pytest.mark.feature("priorities-sweep-past-refusal")
def test_a_refused_stale_entry_does_not_hold_the_writes_that_wait_to_be_judged() -> None:
    ledger = RefusingLedger("p-tasks/t1")
    tasks = [{"id": "t1", "state": "done"}, {"id": "t2", "title": "Ship"}]
    [told] = refusing_pass(ledger, [write(1, "tasks/t2", "Ship it.")], tasks=tasks)
    assert told.startswith("cleared the priority on tasks/t2: the classifier judged")


@pytest.mark.feature("priorities-sweep-past-refusal")
def test_a_refused_judged_entry_is_not_told_as_cleared_and_the_next_one_is_judged(
    capsys: pytest.CaptureFixture[str],
) -> None:
    ledger = RefusingLedger("p-followups/f1")
    followups = [{"id": "f1", "text": "Pick a port"}, {"id": "f2", "text": "Pick a name"}]
    events = [write(1, "followups/f1", "Port nine."), write(2, "followups/f2", "Call it nine.")]
    [told] = refusing_pass(ledger, events, followups=followups)
    assert told.startswith("cleared the priority on followups/f2: ")
    assert [path for path in ledger.other if path.endswith("/done")] == ["followups/f2/done"]
    assert capsys.readouterr().err.count("p-followups/f1") == 1


class StubbornLedger(FileLedger):
    """The real ledger ops behind a server that refuses every write that clears a priority while ``refusing`` is set."""

    refusing = True

    def _call(self, slug: str, ops: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        clears = [op["id"] for op in ops or [] if op["op"] == "priority_clear"]
        if self.refusing and clears:
            error = ledger_client.LedgerRefused(f"ledger {slug} refused: the clear is held")
            error.rejected = clears
            raise error
        return super()._call(slug, ops)


def notices(path: str) -> list[str]:
    name, item_id = path.split("/")
    comments = next(i for i in state(SLUG)[name] if i["id"] == item_id)["comments"]
    return [c["text"] for c in comments if c["text"].startswith("Priority cleared by the swarm")]


@pytest.mark.feature("priority-clear-before-comment")
@pytest.mark.parametrize("blocked", [False, True])
def test_a_refused_clear_leaves_no_comment_and_a_later_pass_clears_and_comments_once(
    env: tuple[RedisStore, FileLedger], blocked: bool, capsys: pytest.CaptureFixture[str]
) -> None:
    store, ledger = env[0], StubbornLedger()
    path = "tasks/t1" if blocked else item("followups")
    if blocked:
        env[1].update_task(SLUG, "t1", {"state": "blocked"})
    else:
        raise_priority(env, path)
    run(env)
    agent_comment(path, "The port is set to nine thousand, nothing waits now.")
    assert run((store, ledger)) == []
    silent = Judge(error=ClassifierUnavailable("down"))
    assert run((store, ledger), silent) == []
    log = capsys.readouterr().err
    assert log.count(f"{priorities()[path]['id']} not cleared, the ledger refused it") == 2
    assert log.count("the clear is held") == 2
    assert notices(path) == []
    assert blocked or not state(SLUG)["followups"][0].get("done")
    ledger.refusing = False
    reason = "the classifier judged that the comment from an agent resolves it, at probability 0.90"
    assert run((store, ledger), silent) == [f"cleared the priority on {path}: {reason}"]
    assert run((store, ledger), silent) == []
    assert silent.asked == []
    assert notices(path) == [f"Priority cleared by the swarm: {reason}."]
    assert path not in priorities()
    assert blocked or state(SLUG)["followups"][0]["done"] is True


@pytest.mark.feature("priority-clear-before-comment")
@pytest.mark.parametrize("change", ["his decision", "raised again"])
def test_a_refused_clear_is_forgotten_once_its_write_no_longer_counts(
    env: tuple[RedisStore, FileLedger], change: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    store, ledger, path = env[0], StubbornLedger(), item("followups")
    raise_priority(env, path)
    run(env)
    agent_comment(path, "The port is set to nine thousand, nothing waits now.")
    assert run((store, ledger)) == []
    if change == "his decision":
        core.sync(SLUG, ops=[{"op": "set", "id": "s", "by": "boss", "path": f"{path}/needs_operator", "value": True}])
    else:
        raise_priority(env, path, "Pick another port, that one is taken.")
    ledger.refusing = False
    silent = Judge(error=ClassifierUnavailable("down"))
    assert run((store, ledger), silent) == []
    if change == "his decision":
        core.sync(SLUG, ops=[{"op": "set", "id": "u", "by": "boss", "path": f"{path}/needs_operator", "value": False}])
    assert run((store, ledger), silent) == []
    assert path in priorities()
    assert notices(path) == [] and cleared(path) == []


@pytest.mark.feature("priorities-sweep-past-refusal")
def test_an_outage_ends_the_sweep_at_once(monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[str] = []

    class DownLedger(ledger_client.LedgerClient):
        def _call(self, slug: str, ops: list[dict[str, Any]] | None = None) -> dict[str, Any]:
            asked.extend(op["target"] for op in ops or [])
            raise ledger_client.LedgerUnreachable("ledger server not answering")

    monkeypatch.setattr(ledger_client, "OPS_LIMIT", 1)
    with pytest.raises(ledger_client.LedgerUnreachable):
        refusing_pass(DownLedger(), tasks=[{"id": "t1", "state": "done"}, {"id": "t2", "state": "done"}])
    assert asked == ["p-tasks/t1"]
