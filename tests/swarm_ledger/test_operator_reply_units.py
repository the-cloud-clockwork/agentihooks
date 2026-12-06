from types import SimpleNamespace
from typing import Any, cast

import pytest

from scripts.swarm import ledger_client, operator_mail, prompt
from scripts.swarm.store import MASTER, AgentRecord, RedisStore, SwarmConfig
from scripts.swarm_ledger import ledger_comments, ledger_core, ledger_gate, watch_ledger
from scripts.swarm_ledger.op_context import OpContext

SLUG = "replyunits"
BOSS = "replyunits-master-1"
ENG = "replyunits-eng-1"
ANSWER = "It is ready now."


def own_slug(slug: str) -> frozenset[str]:
    return frozenset({slug})


def watcher(since: int, everything: bool = False, name: str = BOSS) -> watch_ledger.Watch:
    return watch_ledger.Watch(SimpleNamespace(all=everything, name=name, slug=SLUG, since_rev=since), None, None)


@pytest.mark.feature("operator-answer-threads-under-his-comment")
def test_relay_comment_sends_the_id_of_the_comment_it_answers(monkeypatch: pytest.MonkeyPatch) -> None:
    sent: list[list[dict[str, Any]]] = []

    def call(slug: str, ops: list[dict[str, Any]]) -> dict[str, list[str]]:
        sent.append(ops)
        return {"rejected": []}

    monkeypatch.setattr(ledger_client, "_ledger", lambda: SimpleNamespace(call=call))
    ledger_client.LedgerClient().relay_comment(SLUG, "tasks/t1", ANSWER, BOSS, "item-1", "c-ask")
    op = {"op": "add", "id": "item-1", "by": BOSS, "thread": "tasks/t1/comments", "text": ANSWER, "to": "operator"}
    assert sent == [[{**op, "reply_to": "c-ask"}]]


@pytest.mark.feature("operator-answer-threads-under-his-comment")
def test_an_answer_comment_to_the_operator_may_name_the_comment_it_answers() -> None:
    op = {"op": "add", "thread": "phases/p1/comments", "id": "r-1", "text": ANSWER, "by": BOSS, "to": "operator"}
    assert ledger_core.check_op({**op, "reply_to": "c-ask"}) is None


@pytest.mark.feature("operator-answer-threads-under-his-comment")
@pytest.mark.parametrize("reply_to, kept", [("c-ask", {"reply_to": "c-ask"}), ("c-mine", {})])
def test_post_answer_keeps_only_the_id_of_his_comment(reply_to: str, kept: dict[str, str]) -> None:
    thread = [{"id": "c-ask", "by": "operator", "text": "when"}, {"id": "c-mine", "by": BOSS, "text": "soon"}]
    op = {"op": "add", "id": "r-1", "by": BOSS, "text": ANSWER, "to": "operator", "reply_to": reply_to}
    ctx = SimpleNamespace(meta={}, at=7, record=lambda *args, **fields: None)
    ledger_comments.post_answer(thread, op, cast(OpContext, ctx), "tasks/t1")
    assert thread[-1] == {"id": "r-1", "by": BOSS, "at": 7, "text": ANSWER, "to": "operator", **kept}


@pytest.mark.feature("watch-owner-falls-back-from-a-gone-claimant")
def test_live_names_holds_only_the_agents_still_working(monkeypatch: pytest.MonkeyPatch) -> None:
    import fakeredis

    store = RedisStore(fakeredis.FakeRedis(server=fakeredis.FakeServer(), decode_responses=True))
    monkeypatch.setattr(operator_mail, "connect", lambda: store)
    assert operator_mail.live_names(SLUG) is None
    store.create(SwarmConfig(SLUG, "/repo", 1, 1))
    store.put_agent(SLUG, AgentRecord(BOSS, MASTER, MASTER))
    store.put_agent(SLUG, AgentRecord(ENG, "eng", "t1", state="finished"))
    assert operator_mail.live_names(SLUG) == frozenset({BOSS})


@pytest.mark.feature("watch-owner-falls-back-from-a-gone-claimant")
def test_the_owner_takes_a_crew_claim_only_from_a_live_holder() -> None:
    members = {BOSS: {"role": "orchestrator"}, ENG: {"claims": ["tasks/t1"]}}
    event = {"target": "tasks/t1"}
    assert ledger_gate.owner(event, members, (), frozenset({BOSS, ENG})) == ENG
    assert ledger_gate.owner(event, members, (), frozenset({BOSS})) == BOSS


@pytest.mark.feature("watch-owner-falls-back-from-a-gone-claimant")
@pytest.mark.parametrize(
    "since, events",
    [
        (0, [{"by": "operator", "target": "tasks/t1"}]),
        (5, [{"rev": 3, "by": "operator", "target": "tasks/t1"}, {"rev": 9, "by": ENG, "target": "tasks/t1"}]),
        (0, [{"rev": 2, "by": "operator"}]),
    ],
)
def test_the_watch_reads_no_live_set_without_a_new_operator_task_write(
    monkeypatch: pytest.MonkeyPatch, since: int, events: list[dict[str, Any]]
) -> None:
    monkeypatch.setattr(operator_mail, "live_names", own_slug)
    assert watcher(since).live({"events": events}) is None


@pytest.mark.feature("watch-owner-falls-back-from-a-gone-claimant")
@pytest.mark.parametrize("everything, name", [(True, BOSS), (False, "")])
def test_an_all_or_unnamed_watch_reads_no_live_set(
    monkeypatch: pytest.MonkeyPatch, everything: bool, name: str
) -> None:
    monkeypatch.setattr(operator_mail, "live_names", own_slug)
    events = [{"rev": 1, "by": "operator", "target": "tasks/t1"}]
    assert watcher(0, everything, name).live({"events": events}) is None


@pytest.mark.feature("watch-owner-falls-back-from-a-gone-claimant")
@pytest.mark.parametrize(
    "since, events",
    [
        (5, [{"rev": 1, "by": "operator", "target": "chat"}, {"rev": 6, "by": "operator", "target": "tasks/t1"}]),
        (0, [{"rev": 1, "by": "operator", "target": "tasks/t1"}]),
    ],
)
def test_the_watch_reads_the_live_set_of_its_own_swarm_for_a_new_operator_task_write(
    monkeypatch: pytest.MonkeyPatch, since: int, events: list[dict[str, Any]]
) -> None:
    monkeypatch.setattr(operator_mail, "live_names", own_slug)
    assert watcher(since).live({"events": events}) == frozenset({SLUG})


@pytest.mark.feature("operator-reply-rules-name-the-thread")
def test_the_master_prompt_answers_the_operator_under_his_line() -> None:
    text = prompt.build_master("sw", "/repo", "m", {})
    rule = 'agentihooks msg reply <id> "<text>", so the answer shows under his line.'
    assert rule in text
    assert "A reply appears under the source comment or chat line." in text
