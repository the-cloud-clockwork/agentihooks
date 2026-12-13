"""A master's learned note, ledger comment and follow up carry a warrant, refused in the gate log and counted per master."""

import argparse
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.gates import catalog, master_warrant
from scripts.gates import log as gate_log
from scripts.gates.base import Who
from scripts.inbox.seats import DEFAULT_MATURITY
from scripts.swarm import learned_cli, status
from scripts.swarm.store import RedisStore, SwarmConfig, SwarmError
from scripts.swarm_ledger import ledger_core as core
from scripts.swarm_ledger import new_ledger
from tests.helpers.seat import SLUG as SWARM
from tests.helpers.seat import seat_agent
from tests.swarm.test_cli import env, run  # noqa: F401
from tests.swarm_ledger import legacy_page

LEDGER = "warrant-2026-01-01"
MASTER, SLAVE, ENGINEER = "master@a1b2c3-0001", "slave@a1b2c3-0002", "engineer@a1b2c3-0001"
LEDGER_MASTER, LEDGER_ENGINEER = "master@abcdef-0003", "engineer@abcdef-0001"
ONE = "Restart hive one by hand because it stalled on 9 December"
BARE = "Restart hive one by hand because it stalls"
QUOTED = 'Keep caps at four because the operator typed: "caps stay at four"'
MERGED = "Queue fixes first because merged pull request 15790 showed the gain"
RELEASED = "Sync hive one by hand because release 2.17.1442 left it behind"
TWICE = "Sync hive one by hand because it stayed behind on 9 December and again on 10 December"
CAUSE = "The cause is the stale lease, the restart log shows it held for an hour"


def rows(home: Path | None = None, slug: str = SWARM) -> list[tuple[str, str, str, str, str]]:
    return [(r["gate"], r["kind"], r["agent"], r["tool"], r["reason"]) for r in gate_log.since(slug, 0, home)]


@pytest.mark.feature("master-warrant")
@pytest.mark.parametrize(
    "text",
    [
        QUOTED,
        'Keep caps at four because the Operator wrote "caps stay at four"',
        "Keep caps at four because the operator said: caps stay at four",
        "Keep caps at four because the operator ruled:caps stay",
        "Keep caps at four because the operator ordered “caps stay at four”",
        MERGED,
        "Queue fixes first because https://github.com/o/r/pull/12 was merged",
        "Sync by hand because on 9 December the operator typed in the master pane: sync it by hand",
        "Queue fixes first because pull request #15790 merged",
        RELEASED,
        "Sync by hand because releases 2.17.1447 to 2.17.1449 left it behind",
        "Sync by hand because release v3.1 left it behind",
        "Sync by hand because released v1.4.2 fixed it",
        TWICE,
        "Sync by hand because it stalled on 9 December and December 10",
        "Sync by hand because it stalled on 2026-12-09 and 2026-12-10",
        "Sync by hand because it stalled on 1st May and 2nd May",
    ],
)
def test_a_note_with_a_warrant_passes(text: str) -> None:
    assert master_warrant.note_refusal(text) == ""


@pytest.mark.feature("master-warrant")
@pytest.mark.parametrize(
    "text",
    [
        BARE,
        "Keep caps at four because the operator said so",
        'Keep caps at four because "caps stay at four" was typed',
        "Queue fixes first because pull request 15790 is open",
        "Queue fixes first because it merged",
        "Sync by hand because the next release left it behind",
        "Sync by hand because release 7 left it behind",
        "Sync by hand because release 500 rows left it behind",
        "Sync by hand because releases 1447 to 1449 left it behind",
        "Sync by hand because it released in 2026",
        'Use "--lift" because the operator wants speed',
        "Queue fixes first because #15790 merged",
        "Queue fixes first because they merged the cache keys, see pull request 12",
        CAUSE,
    ],
)
def test_a_note_without_a_warrant_is_refused(text: str) -> None:
    assert master_warrant.note_refusal(text) == master_warrant.NOTE_NEEDS


@pytest.mark.feature("master-warrant")
@pytest.mark.parametrize(
    "text",
    [
        ONE,
        "Sync by hand because it stalled on 9 December and again on 9 December",
        "Sync by hand because it stalled on 9th December and December 9",
        "Sync by hand because it stalled on 2026-12-09",
        "Sync by hand because it stalled on 9 December (2026-12-09)",
        "Sync by hand because it may 3 times stall, as on 9 December",
    ],
)
def test_a_note_naming_one_incident_is_refused_with_that_reason(text: str) -> None:
    assert master_warrant.note_refusal(text) == master_warrant.ONE_INCIDENT


@pytest.mark.feature("master-warrant")
def test_incidents_count_each_distinct_day_once() -> None:
    assert master_warrant.incidents("9 December, December 10, 2026-12-11 and 9 december") == 3
    assert master_warrant.incidents("on 31 May and May 30th") == 2
    assert master_warrant.incidents("no date here, only 12 items") == 0
    assert master_warrant.incidents("9 December (2026-12-09) and 2026-01-09") == 2
    assert master_warrant.incidents("it may 3 times") == 0


@pytest.mark.feature("master-warrant")
@pytest.mark.parametrize("text", [MERGED, RELEASED, CAUSE, "The root cause was the lease, the evidence is the log"])
def test_a_comment_with_a_warrant_passes(text: str) -> None:
    assert master_warrant.talk_refusal(text) == ""


@pytest.mark.feature("master-warrant")
@pytest.mark.parametrize(
    "text",
    [
        "Watching the queue",
        "The cause is the stale lease",
        "The log shows the lease held for an hour",
        "The cause is unknown, the logs show nothing",
        "The likely cause is the lease, the log shows it",
        "We suspect the cause is the lease, the log shows it",
        QUOTED,
        TWICE,
    ],
)
def test_a_comment_without_a_warrant_is_refused(text: str) -> None:
    assert master_warrant.talk_refusal(text) == master_warrant.TALK_NEEDS


@pytest.mark.feature("master-warrant")
def test_the_refusals_keep_their_words() -> None:
    assert master_warrant.NAME == "warrant"
    assert master_warrant.DEFAULT_MODE == "enforce"
    assert master_warrant.MASTER_LANES == ("master", "slave")
    assert master_warrant.WINDOW_MS == 86_400_000
    assert master_warrant.NOTE_NEEDS == (
        "a master note needs a warrant: the operator's quoted words, a merged pull request, a release, "
        "or evidence from two or more dated incidents"
    )
    assert master_warrant.ONE_INCIDENT == (
        "a master note naming one incident carries no warrant: name a second dated incident, "
        "the operator's quoted words, a merged pull request or a release"
    )
    assert master_warrant.TALK_NEEDS == (
        "master warrant refused: a master comment or follow up names a merged pull request, a release, "
        "or a proven cause with its evidence; a reply to the operator's own message is exempt"
    )


@pytest.mark.feature("master-warrant")
@pytest.mark.parametrize(
    ("gates", "mode"),
    [
        ({}, "enforce"),
        ({"warrant": "observe"}, "observe"),
        ({"warrant": "off"}, "off"),
        ({"warrant": "enforce"}, "enforce"),
        ({"warrant": "maybe"}, "enforce"),
        ({"talk": "off"}, "enforce"),
    ],
)
def test_the_mode_comes_from_the_swarm_gates_entry(gates: dict[str, str], mode: str) -> None:
    assert master_warrant.mode_of(gates) == mode


@pytest.mark.feature("master-warrant")
def test_the_catalog_offers_the_gate_at_its_default() -> None:
    assert catalog.defaults()["warrant"] == "enforce"


@pytest.mark.feature("master-warrant")
def test_counts_take_only_this_gates_denies_per_agent() -> None:
    log_rows: list[dict[str, Any]] = [
        {"gate": "warrant", "kind": "deny", "agent": "master@a"},
        {"gate": "warrant", "kind": "deny", "agent": "master@a"},
        {"gate": "warrant", "kind": "observe", "agent": "master@a"},
        {"gate": "warrant", "kind": "deny", "agent": "slave@b"},
        {"gate": "talk", "kind": "deny", "agent": "master@a"},
    ]
    assert master_warrant.counts(log_rows) == {"master@a": 2, "slave@b": 1}


@pytest.mark.feature("master-warrant")
def test_refusals_count_the_last_day_of_the_gate_log(tmp_path: Path) -> None:
    now = 10 * master_warrant.WINDOW_MS
    who = Who(name=MASTER, swarm=SWARM)
    for at in (now - master_warrant.WINDOW_MS - 1, now - master_warrant.WINDOW_MS, now):
        gate_log.append(SWARM, gate_log.Row.of("warrant", "deny", who, "learned", "r", at), tmp_path)
    assert master_warrant.refusals(SWARM, now, tmp_path) == {MASTER: 2}


@pytest.mark.feature("master-warrant")
def test_status_reports_the_refusals_per_master(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(gate_log, "swarm_home", lambda: tmp_path)
    monkeypatch.setattr(status, "now_ms", lambda: 5 * master_warrant.WINDOW_MS)
    seen: list[tuple[str, int]] = []
    monkeypatch.setattr(master_warrant, "refusals", lambda slug, now: seen.append((slug, now)) or {MASTER: 3})
    assert status.warrant_refusals("sw") == {MASTER: 3}
    assert seen == [("sw", 5 * master_warrant.WINDOW_MS)]


def _seated(seated: tuple[Any, Any, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch, **gates: str) -> Any:
    monkeypatch.setattr(gate_log, "swarm_home", lambda: tmp_path)
    swarm, ledger, _ = seated
    run("sw", "create", "--repo", "/repo")
    run("sw", "start")
    seat_agent(swarm, ledger, SWARM, "t1")
    if gates:
        swarm.update(SWARM, gates=gates)
    return swarm


@pytest.mark.feature("master-warrant")
@pytest.mark.parametrize(("text", "reason"), [(ONE, "ONE_INCIDENT"), (BARE, "NOTE_NEEDS")])
def test_a_master_note_without_a_warrant_is_refused_and_logged(
    env: tuple[Any, Any, Any],  # noqa: F811
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    text: str,
    reason: str,
) -> None:
    swarm = _seated(env, tmp_path, monkeypatch)
    capsys.readouterr()
    refused = getattr(master_warrant, reason)
    assert run("sw", "--as", MASTER, "learned", text) == 1
    assert capsys.readouterr().err == f"swarm: {refused}\n"
    assert swarm.memory.learned("master@sw") == []
    assert rows(tmp_path) == [("warrant", "deny", MASTER, "learned", refused)]
    assert [r["task"] for r in gate_log.since(SWARM, 0, tmp_path)] == [""]


@pytest.mark.feature("master-warrant")
@pytest.mark.parametrize("text", [QUOTED, MERGED, RELEASED, TWICE])
def test_a_master_note_with_a_warrant_is_written(
    env: tuple[Any, Any, Any],  # noqa: F811
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    text: str,
) -> None:
    swarm = _seated(env, tmp_path, monkeypatch)
    assert run("sw", "--as", MASTER, "learned", text) == 0
    assert [note["text"] for note in swarm.memory.learned("master@sw")] == [text]
    assert rows(tmp_path) == []


@pytest.mark.feature("master-warrant")
def test_the_canon_warrant_joins_the_note_and_keeps_its_own_refusal_first(
    env: tuple[Any, Any, Any],  # noqa: F811
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    from scripts.inbox import warrant

    swarm = _seated(env, tmp_path, monkeypatch)
    capsys.readouterr()
    assert run("sw", "--as", MASTER, "learned", BARE, "--maturity", "canon") == 1
    assert capsys.readouterr().err == f"swarm: {warrant.NEEDED}\n"
    assert run("sw", "--as", MASTER, "learned", BARE, "--maturity", "canon", "--warrant", "it held") == 1
    assert capsys.readouterr().err == f"swarm: {master_warrant.NOTE_NEEDS}\n"
    words = 'the operator typed: "restart by hand"'
    assert run("sw", "--as", MASTER, "learned", BARE, "--maturity", "canon", "--warrant", words) == 0
    assert [note["text"] for note in swarm.memory.learned("master@sw")] == [BARE]
    assert rows(tmp_path) == [("warrant", "deny", MASTER, "learned", master_warrant.NOTE_NEEDS)]


@pytest.mark.feature("master-warrant")
def test_an_engineer_note_needs_no_warrant(
    env: tuple[Any, Any, Any],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    swarm = _seated(env, tmp_path, monkeypatch)
    assert run("sw", "--as", ENGINEER, "learned", ONE) == 0
    assert [note["text"] for note in swarm.memory.learned("eng-1@sw")] == [ONE]
    assert rows(tmp_path) == []


@pytest.mark.feature("master-warrant")
def test_observe_writes_the_note_and_logs_the_would_be_refusal(
    env: tuple[Any, Any, Any],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    swarm = _seated(env, tmp_path, monkeypatch, **{"warrant": "observe"})
    assert run("sw", "--as", MASTER, "learned", ONE) == 0
    assert [note["text"] for note in swarm.memory.learned("master@sw")] == [ONE]
    assert rows(tmp_path) == [("warrant", "observe", MASTER, "learned", master_warrant.ONE_INCIDENT)]


@pytest.mark.feature("master-warrant")
def test_off_writes_the_note_and_logs_nothing(
    env: tuple[Any, Any, Any],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    swarm = _seated(env, tmp_path, monkeypatch, **{"warrant": "off"})
    assert run("sw", "--as", MASTER, "learned", ONE) == 0
    assert [note["text"] for note in swarm.memory.learned("master@sw")] == [ONE]
    assert rows(tmp_path) == []


@pytest.mark.feature("master-warrant")
def test_learn_refuses_a_master_note_before_it_writes(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr(gate_log, "swarm_home", lambda: tmp_path)
    written: list[Any] = []
    store: Any = SimpleNamespace(
        config=lambda slug: SimpleNamespace(gates={}),
        memory=SimpleNamespace(learn=lambda *a, **k: written.append(a)),
    )
    args = argparse.Namespace(text=ONE, maturity=DEFAULT_MATURITY, slug=SWARM)
    agent = SimpleNamespace(name=MASTER, lane="master")
    with pytest.raises(SwarmError) as refused:
        learned_cli.learn(store, f"master@{SWARM}", MASTER, args, 0, "", agent)
    assert str(refused.value) == master_warrant.ONE_INCIDENT
    assert written == []
    assert rows(tmp_path) == [("warrant", "deny", MASTER, "learned", master_warrant.ONE_INCIDENT)]


@pytest.fixture
def redis(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    import fakeredis

    monkeypatch.setattr(core, "LEDGER_DIR", tmp_path / "ledgers")
    core.LEDGER_DIR.mkdir()
    client = fakeredis.FakeRedis(decode_responses=True)
    RedisStore(client).create(SwarmConfig(LEDGER, "repo", 1, 1))
    content = {"title": "Demo", "overview": "o", "sources": [], "phases": [{"title": "one", "description": "d"}]}
    html_path, _ = legacy_page.paths(LEDGER, core)
    html_path.write_text(legacy_page.render(new_ledger.build_doc(content), LEDGER, 8765), encoding="utf-8")
    core.sync(LEDGER)
    return client


class Passed:
    def __init__(self) -> None:
        self.ops: list[dict[str, Any]] = []

    def apply(self, doc: Any, op: dict[str, Any], ctx: Any, apply: Any) -> bool:
        self.ops.append(op)
        return apply(doc, op, ctx)


def write(redis: Any, home: Path, op: dict[str, Any], inner: Passed | None = None) -> tuple[Any, list[str]]:
    gate = master_warrant.Gate(LEDGER, inner or Passed(), connect=lambda: redis, home=home)
    return core.sync(LEDGER, ops=[op], gate=gate)


def comment(by: str, text: str, n: str = "c1", **extra: Any) -> dict[str, Any]:
    return {"op": "add", "thread": "phases/p1/comments", "id": n, "text": text, "by": by, **extra}


def followup(by: str, text: str) -> dict[str, Any]:
    return {"op": "add_item", "id": "f1", "by": by, "list": "followups", "text": text}


@pytest.mark.feature("master-warrant")
@pytest.mark.parametrize("op", [comment(LEDGER_MASTER, "Watching the queue"), followup(LEDGER_MASTER, "Look later")])
def test_a_master_comment_or_follow_up_without_a_warrant_is_refused(
    redis: Any, tmp_path: Path, op: dict[str, Any]
) -> None:
    inner = Passed()
    state, rejected = write(redis, tmp_path, op, inner)
    assert rejected == [op["id"]]
    assert state["_meta"]["warnings"] == [master_warrant.TALK_NEEDS]
    assert inner.ops == []
    assert rows(tmp_path, LEDGER) == [("warrant", "deny", LEDGER_MASTER, "ledger", master_warrant.TALK_NEEDS)]


@pytest.mark.feature("master-warrant")
@pytest.mark.parametrize(
    "op",
    [
        comment(LEDGER_MASTER, CAUSE),
        followup(LEDGER_MASTER, MERGED),
        comment("slave@abcdef-0004", RELEASED),
        comment(LEDGER_ENGINEER, "Watching the queue"),
        followup(LEDGER_ENGINEER, "Look later"),
        {"op": "add", "thread": "chat", "id": "m1", "text": "Carry on", "by": LEDGER_MASTER},
        {"op": "task_add", "id": "t-add", "by": LEDGER_MASTER, "task": "t1", "title": "t", "lane": "eng"},
    ],
)
def test_a_warranted_or_other_write_goes_through(redis: Any, tmp_path: Path, op: dict[str, Any]) -> None:
    inner = Passed()
    write(redis, tmp_path, op, inner)
    assert inner.ops == [op]
    assert rows(tmp_path, LEDGER) == []


@pytest.mark.feature("master-warrant")
def test_a_slave_comment_without_a_warrant_is_refused(redis: Any, tmp_path: Path) -> None:
    _, rejected = write(redis, tmp_path, comment("slave@abcdef-0004", "Watching"))
    assert rejected == ["c1"]


@pytest.mark.feature("master-warrant")
def test_an_edit_of_a_master_comment_is_held_to_the_warrant(redis: Any, tmp_path: Path) -> None:
    write(redis, tmp_path, comment(LEDGER_MASTER, CAUSE))
    edit = {"op": "edit", "thread": "phases/p1/comments", "id": "c1", "text": "Watching", "by": LEDGER_MASTER}
    _, rejected = write(redis, tmp_path, edit)
    assert rejected == ["c1"]


@pytest.mark.feature("master-warrant")
def test_a_reply_to_the_operator_is_exempt(redis: Any, tmp_path: Path) -> None:
    core.sync(LEDGER, ops=[{"op": "add", "thread": "phases/p1/comments", "id": "o1", "text": "Why is it slow"}])
    inner = Passed()
    reply = comment(LEDGER_MASTER, "It waits on the queue", "c2")
    write(redis, tmp_path, reply, inner)
    unanswered = comment(LEDGER_MASTER, "It waits on the queue", "c3", to="operator")
    _, rejected = write(redis, tmp_path, unanswered, inner)
    assert rejected == ["c3"]
    assert inner.ops == [reply]
    assert rows(tmp_path, LEDGER) == [("warrant", "deny", LEDGER_MASTER, "ledger", master_warrant.TALK_NEEDS)]


@pytest.mark.feature("master-warrant")
def test_a_comment_after_an_agent_comment_is_not_a_reply(redis: Any, tmp_path: Path) -> None:
    core.sync(LEDGER, ops=[{"op": "add", "thread": "phases/p1/comments", "id": "o1", "text": "Why is it slow"}])
    write(redis, tmp_path, comment(LEDGER_ENGINEER, "Looking", "c1"))
    _, rejected = write(redis, tmp_path, comment(LEDGER_MASTER, "It waits on the queue", "c2"))
    assert rejected == ["c2"]


@pytest.mark.feature("master-warrant")
def test_a_reply_by_id_to_an_operator_line_is_exempt(redis: Any, tmp_path: Path) -> None:
    doc = {"phases": [{"id": "p1", "comments": [{"id": "o1", "by": "operator"}, {"id": "a1", "by": LEDGER_ENGINEER}]}]}
    op = comment(LEDGER_MASTER, "It waits", "c2", reply_to="o1")
    assert master_warrant.replies(doc, op)
    assert not master_warrant.replies(doc, {**op, "reply_to": "a1"})
    gone = {"phases": [{"id": "p1", "comments": [{"id": "o1", "by": "operator", "deleted": True}]}]}
    assert not master_warrant.replies(gone, op)
    assert not master_warrant.replies({"phases": []}, op)
    unnamed = {"phases": [{"id": "p1", "comments": [{"by": "operator"}, {"id": "a1", "by": LEDGER_ENGINEER}]}]}
    assert not master_warrant.replies(unnamed, comment(LEDGER_MASTER, "It waits", "c2"))
    assert master_warrant.replies(unnamed, op) is False
    slashed = {"phases": [{"id": "p1/a", "comments": [{"id": "o1", "by": "operator"}]}]}
    assert master_warrant.replies(slashed, {**op, "thread": "phases/p1/a/comments"})


@pytest.mark.feature("master-warrant")
@pytest.mark.parametrize(("mode", "kinds"), [("observe", ["observe"]), ("off", [])])
def test_observe_and_off_let_the_write_land(redis: Any, tmp_path: Path, mode: str, kinds: list[str]) -> None:
    RedisStore(redis).update(LEDGER, gates={"warrant": mode})
    inner = Passed()
    _, rejected = write(redis, tmp_path, comment(LEDGER_MASTER, "Watching"), inner)
    assert rejected == []
    assert len(inner.ops) == 1
    assert [r[1] for r in rows(tmp_path, LEDGER)] == kinds


@pytest.mark.feature("master-warrant")
def test_a_crashed_gate_lets_the_write_through_and_logs_it(redis: Any, tmp_path: Path) -> None:
    from redis.exceptions import ConnectionError as Down

    def broken() -> Any:
        raise Down("no redis")

    inner = Passed()
    gate = master_warrant.Gate(LEDGER, inner, connect=broken, home=tmp_path)
    _, rejected = core.sync(LEDGER, ops=[comment(LEDGER_MASTER, "Watching")], gate=gate)
    assert rejected == []
    assert len(inner.ops) == 1
    assert rows(tmp_path, LEDGER) == [("warrant", "fail-open", LEDGER_MASTER, "ledger", "ConnectionError: no redis")]


@pytest.mark.feature("master-warrant")
def test_a_swarm_without_a_config_lets_the_write_through_and_logs_it(redis: Any, tmp_path: Path) -> None:
    inner = Passed()
    gate = master_warrant.Gate("no-such-swarm", inner, connect=lambda: redis, home=tmp_path)
    _, rejected = core.sync(LEDGER, ops=[comment(LEDGER_MASTER, "Watching")], gate=gate)
    assert rejected == []
    assert len(inner.ops) == 1
    assert rows(tmp_path, "no-such-swarm") == [
        ("warrant", "fail-open", LEDGER_MASTER, "ledger", "SwarmError: no swarm no-such-swarm")
    ]


@pytest.mark.feature("master-warrant")
def test_the_ledger_write_chain_holds_the_gate_inside_the_blocker_protocol() -> None:
    from scripts.swarm_ledger import api_service, ledger_blockers

    chain = api_service.write_gate("sw")
    protocol = chain.inner.inner
    assert isinstance(protocol, ledger_blockers.Gate)
    assert isinstance(protocol.inner, master_warrant.Gate)
    assert protocol.inner.slug == "sw"
    assert type(protocol.inner.inner).__name__ == "Budget"
