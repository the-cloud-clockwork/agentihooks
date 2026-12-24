"""The talk count: the ledger server counts eng, ci and review talk writes between outcomes and refuses none."""

import json
import threading
from functools import partial
from pathlib import Path
from typing import Any

import pytest

from scripts.gates import progress, talk
from scripts.swarm.store import RedisStore, SwarmConfig
from scripts.swarm_ledger import ledger_core as core
from scripts.swarm_ledger import new_ledger
from tests.swarm_ledger import legacy_page

SLUG = "talk-2026-01-01"
ENG, CI, MASTER = "engineer@abcdef-0001", "ci@abcdef-0002", "master@abcdef-0003"
OPERATOR_LINE = "o-0"


@pytest.fixture
def redis(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    from tests.store_double import StoreDouble

    monkeypatch.setattr(core, "LEDGER_DIR", tmp_path / "ledgers")
    core.LEDGER_DIR.mkdir()
    client = StoreDouble()
    RedisStore(client).create(SwarmConfig(SLUG, "repo", 1, 1))
    content = {"title": "Demo", "overview": "o", "sources": [], "phases": [{"title": "one", "description": "d"}]}
    html_path, _ = legacy_page.paths(SLUG, core)
    html_path.write_text(legacy_page.render(new_ledger.build_doc(content), SLUG, 8765), encoding="utf-8")
    core.sync(SLUG)
    core.sync(SLUG, ops=[{"op": "add", "thread": "chat", "id": OPERATOR_LINE, "text": "Carry on"}])
    return client


def budget(redis: Any, home: Path) -> talk.Budget:
    return talk.Budget(SLUG, connect=lambda: redis, home=home)


def kept(gate: talk.Budget, *ops: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    """Write the ops through the gate, then publish it as the write route does after the commit."""
    state, rejected = core.sync(SLUG, ops=list(ops), gate=gate)
    gate.publish(rejected)
    return state, rejected


def say(redis: Any, home: Path, by: str = ENG, n: int = 0) -> tuple[dict[str, Any], list[str]]:
    op = {
        "op": "add",
        "thread": "chat",
        "id": f"m-{by}-{n}",
        "text": f"note {n}",
        "by": by,
        "to": "operator",
        "reply_to": OPERATOR_LINE,
    }
    return kept(budget(redis, home), op)


def outcome(
    redis: Any, home: Path, by: str = ENG, fields: dict[str, Any] | None = None
) -> tuple[dict[str, Any], list[str]]:
    core.sync(SLUG, ops=[{"op": "task_add", "id": "add-t1", "by": "swarm", "task": "t1", "title": "t", "lane": "eng"}])
    op = {"op": "task_update", "id": f"u-{by}", "by": by, "item": "tasks/t1", "fields": fields or {"state": "pr"}}
    return kept(budget(redis, home), op)


def gate_rows(home: Path) -> list[dict[str, Any]]:
    path = home / SLUG / "gates" / "log.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []


def started(redis: Any, by: str = ENG) -> None:
    marks = progress.Progress(redis, SLUG)
    if not marks.read(by).outcome_at:
        marks.outcome(by, "pushed", 1)


def talked(redis: Any, by: str = ENG) -> int:
    return progress.Progress(redis, SLUG).read(by).talk


@pytest.mark.feature("log-only-gates-removed")
@pytest.mark.parametrize("stored", [{"talk": "enforce"}, {"talk": "observe"}, {"talk": "off"}, {}])
def test_talk_past_the_budget_lands_and_is_counted_whatever_mode_is_stored(
    redis: Any, tmp_path: Path, stored: dict[str, str]
) -> None:
    RedisStore(redis).update(SLUG, gates=stored)
    started(redis)
    for n in range(talk.BUDGET + 1):
        assert say(redis, tmp_path, n=n)[1] == []
    state, rejected = say(redis, tmp_path, n=talk.BUDGET + 1)
    assert rejected == []
    assert f"note {talk.BUDGET + 1}" in [m["text"] for m in state["chat"]]
    assert talked(redis) == talk.BUDGET + 2
    assert gate_rows(tmp_path) == []


def test_an_outcome_resets_the_count(redis: Any, tmp_path: Path) -> None:
    started(redis)
    for n in range(3):
        say(redis, tmp_path, n=n)
    _, rejected = outcome(redis, tmp_path)
    assert rejected == []
    assert progress.Progress(redis, SLUG).read(ENG).outcome == "task pr"
    assert talked(redis) == 0


def test_talk_before_the_first_outcome_is_not_counted(redis: Any, tmp_path: Path) -> None:
    for n in range(talk.BUDGET + 3):
        assert say(redis, tmp_path, n=n)[1] == []
    assert talked(redis) == 0
    outcome(redis, tmp_path)
    say(redis, tmp_path, n=99)
    assert talked(redis) == 1


@pytest.mark.feature("log-only-gates-removed")
def test_an_operator_launched_engineer_talks_uncounted(redis: Any, tmp_path: Path) -> None:
    from scripts.swarm.naming import NameRegistry

    names = NameRegistry(redis)
    names.adopt(SLUG, "abcdef", SLUG, "repo")
    launched = names.next(SLUG, "eng", 1)
    names.note(launched, operator="frontend")
    started(redis, by=launched)
    for n in range(3):
        assert say(redis, tmp_path, by=launched, n=n)[1] == []
    assert talked(redis, by=launched) == 0


@pytest.mark.feature("log-only-gates-removed")
def test_talk_owed_to_the_operator_is_not_counted(redis: Any, tmp_path: Path) -> None:
    core.sync(SLUG, ops=[{"op": "join", "id": "j1", "by": ENG}])
    started(redis)
    assert say(redis, tmp_path, n=1)[1] == []
    assert talked(redis) == 1
    core.sync(SLUG, ops=[{"op": "add", "thread": "chat", "id": "q1", "text": f"@{ENG} status?"}])
    assert say(redis, tmp_path, n=2)[1] == []
    assert talked(redis) == 1


@pytest.mark.parametrize(
    ("fields", "kind"),
    [
        ({"state": "done"}, "task done"),
        ({"pr_url": "https://github.com/o/r/pull/1"}, "pull request recorded"),
        ({"proof": {"command": "c", "output": "o"}}, "proof recorded"),
    ],
)
def test_state_pull_request_and_proof_are_outcomes(
    redis: Any, tmp_path: Path, fields: dict[str, str], kind: str
) -> None:
    outcome(redis, tmp_path, fields=fields)
    assert progress.Progress(redis, SLUG).read(ENG).outcome == kind


def test_an_issue_link_is_not_an_outcome(redis: Any, tmp_path: Path) -> None:
    outcome(redis, tmp_path, fields={"issue_url": "https://github.com/o/r/issues/1"})
    assert progress.Progress(redis, SLUG).read(ENG).outcome_at == 0


def test_a_refused_task_update_records_no_outcome(redis: Any, tmp_path: Path) -> None:
    op = {"op": "task_update", "id": "u-x", "by": ENG, "item": "tasks/missing", "fields": {"state": "pr"}}
    _, rejected = kept(budget(redis, tmp_path), op)
    assert rejected == ["u-x"]
    assert progress.Progress(redis, SLUG).read(ENG).outcome_at == 0


def test_comments_and_followups_count_as_talk(redis: Any, tmp_path: Path) -> None:
    started(redis, CI)
    comment = {"op": "add", "thread": "phases/p1/comments", "id": "c1", "text": "did it", "by": CI}
    followup = {"op": "add_item", "id": "f1", "by": CI, "list": "followups", "text": "later"}
    kept(budget(redis, tmp_path), comment, followup)
    assert talked(redis, CI) == 2


@pytest.mark.parametrize("by", [MASTER, "operator", "swarm"])
def test_only_worker_lanes_are_counted(redis: Any, tmp_path: Path, by: str) -> None:
    extra = {} if by == "operator" else {"by": by, "to": "operator", "reply_to": OPERATOR_LINE}
    op = {"op": "add", "thread": "chat", "id": "m-x", "text": "hello", **extra}
    for n in range(talk.BUDGET + 2):
        _, rejected = kept(budget(redis, tmp_path), {**op, "id": f"m-{n}"})
        assert rejected == []
    assert talked(redis, by) == 0


def test_redis_down_lets_the_write_through_and_logs_nothing(redis: Any, tmp_path: Path) -> None:
    def down() -> Any:
        raise ConnectionError("refused")

    op = {"op": "add", "thread": "chat", "id": "m-down", "text": "hi", "by": ENG, "to": "operator"}
    _, rejected = kept(talk.Budget(SLUG, connect=down), {**op, "reply_to": OPERATOR_LINE})
    assert rejected == []
    assert gate_rows(tmp_path) == []


COMMENT = {"op": "add", "thread": "phases/p1/comments", "id": "c1", "text": "did it", "by": ENG}


@pytest.mark.feature("talk-count-outside-the-ledger-lock")
def test_a_counted_write_reaches_the_state_store_only_after_it_is_kept(
    redis: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.swarm import naming

    started(redis)
    reached: list[str] = []

    def connect() -> Any:
        reached.append("connect")
        return redis

    def resolve(name: str) -> str:
        reached.append(name)
        return name

    monkeypatch.setattr(naming, "resolve_name", resolve)
    gate = talk.Budget(SLUG, connect=connect)
    _, rejected = core.sync(SLUG, ops=[COMMENT], gate=gate)
    assert (rejected, reached, talked(redis)) == ([], [ENG], 0)
    gate.publish(rejected)
    assert reached == [ENG, "connect"]
    assert talked(redis) == 1
    gate.publish(rejected)
    assert talked(redis) == 1


@pytest.mark.feature("talk-count-outside-the-ledger-lock")
def test_a_write_the_ledger_rejects_after_the_gate_is_not_counted(redis: Any, tmp_path: Path) -> None:
    started(redis)
    gate = budget(redis, tmp_path)
    core.sync(SLUG, ops=[COMMENT], gate=gate)
    gate.publish([COMMENT["id"]])
    assert talked(redis) == 0


@pytest.mark.feature("talk-count-outside-the-ledger-lock")
def test_publishing_the_write_gate_counts_the_talk_it_admitted(redis: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from scripts.swarm_ledger import api_service

    started(redis)
    monkeypatch.setattr(talk, "Budget", partial(talk.Budget, connect=lambda: redis))
    gate = api_service.write_gate(SLUG)
    _, rejected = core.sync(SLUG, ops=[COMMENT], gate=gate)
    assert (rejected, talked(redis)) == ([], 0)
    gate.publish(rejected)
    assert talked(redis) == 1


def test_the_write_gate_counts_talk_in_the_swarm_store_it_connects_to_itself(
    redis: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.swarm import store
    from scripts.swarm_ledger import api_service

    started(redis)
    monkeypatch.setattr(store, "redis_client", lambda environ=None: redis)
    gate = api_service.write_gate(SLUG)
    _, rejected = core.sync(SLUG, ops=[COMMENT], gate=gate)
    gate.publish(rejected)
    assert (rejected, talked(redis)) == ([], 1)


@pytest.mark.feature("talk-count-outside-the-ledger-lock")
def test_a_warm_writer_answers_before_the_talk_count_and_counts_before_it_ends(redis: Any) -> None:
    from scripts.swarm_ledger import warm_writer

    started(redis)
    release = threading.Event()

    def slow() -> Any:
        assert release.wait(10)
        return redis

    gate = talk.Budget(SLUG, connect=slow)
    with warm_writer.saving_behind(None):
        kept(gate, COMMENT)
        assert talked(redis) == 0
        release.set()
    assert talked(redis) == 1
    assert talk.worker is None


@pytest.mark.parametrize(("ops", "gated"), [([{"op": "ack", "id": "ack-1"}], True), (None, False), ([], False)])
def test_the_server_counts_only_requests_that_carry_ops(
    monkeypatch: pytest.MonkeyPatch, ops: list[dict[str, str]] | None, gated: bool
) -> None:
    from scripts.swarm_ledger import api_service, ledger_server

    seen, seen_changes, changes = [], [], [{"path": "phases/p1/done", "value": True}]

    def sync(
        slug: str,
        changes: list[dict[str, Any]] | None = None,
        ops: list[dict[str, Any]] | None = None,
        gate: Any = None,
    ) -> tuple[dict[str, Any], list[str]]:
        seen.append(gate)
        seen_changes.append(changes)
        return {"_meta": {"members": {}, "rev": 1}, "tasks": []}, []

    monkeypatch.setattr(ledger_server.repository, "apply_ops", sync)
    monkeypatch.setattr(api_service, "relay_to_inbox", lambda slug, state: [])
    monkeypatch.setattr(api_service, "doctor_phrase", lambda slug, state: None)
    handler: Any = api_service.WriteHandler.__new__(api_service.WriteHandler)
    handler.path = f"/api/{SLUG}?view=agent"
    handler.send = lambda code, body, ctype: code
    assert handler.reply_state(SLUG, changes=changes, ops=ops) == 200
    assert [type(gate).__name__ for gate in seen] == (["Fence"] if gated else ["NoneType"])
    assert seen_changes == [changes]
    if gated:
        counter = seen[0].inner.inner.inner
        assert (seen[0].slug, type(counter).__name__, counter.slug) == (SLUG, "Budget", SLUG)


@pytest.mark.parametrize(
    ("op", "counted"),
    [
        ({"op": "add", "thread": "chat"}, False),
        ({"op": "delete", "thread": "chat", "by": ENG}, False),
        ({"op": "edit", "thread": "chat", "by": ENG}, True),
        ({"op": "edit", "thread": "tasks/t1/comments", "by": ENG}, True),
        ({"op": "add", "by": ENG}, False),
    ],
)
def test_talk_is_an_agent_add_or_edit_on_chat_or_comments(op: dict[str, str], counted: bool) -> None:
    assert talk.talk_op(op) is counted


@pytest.mark.parametrize(
    "op",
    [{"op": "add", "fields": {"state": "pr"}}, {"op": "task_update", "fields": {}}, {"op": "task_update"}],
)
def test_only_a_task_update_with_an_outcome_field_is_an_outcome(op: dict[str, Any]) -> None:
    assert talk.outcome_op(op) == ""


def test_an_outcome_is_stamped_at_the_write_time(redis: Any, tmp_path: Path) -> None:
    from types import SimpleNamespace

    op = {"op": "task_update", "id": "u1", "by": ENG, "item": "tasks/t1", "fields": {"state": "pr"}}
    ctx = SimpleNamespace(meta={"events": [], "members": {}}, at=4242, refused=[], author=str)
    gate = budget(redis, tmp_path)
    assert gate.apply({"tasks": []}, op, ctx, lambda d, o, c: True) is True
    gate.publish([])
    assert progress.Progress(redis, SLUG).read(ENG) == progress.Mark(4242, "task pr", 0)


def refused_state(*warnings: str, rejected: tuple[str, ...] = ("m1",)) -> dict[str, Any]:
    return {"rejected": list(rejected), "_meta": {"warnings": list(warnings)}}


def test_the_cli_exits_with_every_refusal_reason() -> None:
    from scripts.swarm_ledger import ledger

    with pytest.raises(SystemExit) as stop:
        ledger.refused(refused_state("refused one", "stale page", "refused two"))
    assert stop.value.code == "refused one; stale page; refused two"


@pytest.mark.parametrize("state", [refused_state("refused old", rejected=()), {"rejected": []}, {}])
def test_the_cli_passes_accepted_writes(state: dict[str, Any]) -> None:
    from scripts.swarm_ledger import ledger

    assert ledger.refused(state) is None


def test_posted_prints_whether_the_write_landed(capsys: pytest.CaptureFixture[str]) -> None:
    from scripts.swarm_ledger import ledger

    ledger.posted({"rejected": []}, [])
    assert json.loads(capsys.readouterr().out) == {"posted": True}
    with pytest.raises(SystemExit) as stop:
        ledger.posted(refused_state("stale page"), [])
    assert stop.value.code == "stale page"
    assert json.loads(capsys.readouterr().out) == {"posted": False}


def test_say_stops_on_a_refusal(monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    from scripts.swarm_ledger import ledger

    monkeypatch.setattr(ledger, "call", lambda slug, ops: refused_state("refused: busy"))
    args = SimpleNamespace(text="hi", name=ENG, long=False, slug=SLUG)
    with pytest.raises(SystemExit) as stop:
        ledger.cmd_say(args)
    assert stop.value.code == "refused: busy"
