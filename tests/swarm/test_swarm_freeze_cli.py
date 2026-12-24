import json
from typing import Any

import pytest

from scripts import ttl
from scripts.gates import Who
from scripts.swarm import clearance, cli, naming
from scripts.swarm.ledger_client import FreezeWords, LedgerClient
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
from tests.swarm.test_cli import env, run  # noqa: F401
from tests.swarm.test_tick import FakeLedger

pytestmark = pytest.mark.unit

MASTER, ENGINEER = "master@c4d5e6-0001", "engineer@c4d5e6-0002"
DISPATCHER, CI, PLANNER = "dispatcher@c4d5e6-0003", "ci@c4d5e6-0004", "planner@c4d5e6-0005"


@pytest.fixture
def swarm(monkeypatch):
    import fakeredis

    store = RedisStore(fakeredis.FakeRedis(decode_responses=True))
    store.create(SwarmConfig("demo", "/repo", state="running", max_eng=2, max_ci=1))
    store.put_agent("demo", AgentRecord(MASTER, "master", "master", seat="master@demo"))
    store.put_agent("demo", AgentRecord(ENGINEER, "eng", "t1"))
    store.put_agent("demo", AgentRecord(DISPATCHER, "dispatch", "dispatcher", seat="dispatcher@demo"))
    store.put_agent("demo", AgentRecord(CI, "ci", "t2"))
    store.put_agent("demo", AgentRecord(PLANNER, "plan", "t3"))
    ledger = FakeLedger([])
    ledger.freezes = []
    ledger.freeze = lambda slug, verb, target, by, words: ledger.freezes.append((slug, verb, target, flat(by, words)))
    ledger.focus_verdicts = lambda slug, target: None  # pyright: ignore[reportAttributeAccessIssue]
    monkeypatch.setattr(cli, "connect", lambda: store)
    monkeypatch.setattr(cli, "LedgerClient", lambda: ledger)
    return store, ledger


def flat(by: str | None, words: FreezeWords) -> dict[str, Any]:
    """Return the author and words of one freeze write as the fields a test compares."""
    fields = (("position", words.position), ("only", words.only), ("lock", words.lock))
    queue = {key: value for key, value in fields if value}
    return {"by": by, "reason": words.reason, "quote": words.quote, **queue}


def acting(monkeypatch, name="", swarm=""):
    monkeypatch.setenv("AGENTIHOOKS_AGENT_NAME", name)
    monkeypatch.setenv("AGENTIHOOKS_SWARM", swarm)


@pytest.mark.parametrize("verb", ["focus", "unfreeze"])
def test_the_operator_writes_each_verb_without_an_author(swarm, monkeypatch, capsys, verb):
    _, ledger = swarm
    acting(monkeypatch)
    assert cli.main(["demo", verb, "plans/a", "--reason", "ship first"]) == 0
    assert ledger.freezes == [("demo", verb, "plans/a", {"by": None, "reason": "ship first", "quote": ""})]
    assert json.loads(capsys.readouterr().out) == {verb: "plans/a", "by": "operator"}


def test_the_master_writes_with_the_operators_words(swarm, monkeypatch):
    _, ledger = swarm
    acting(monkeypatch, MASTER, "demo")
    assert cli.main(["demo", "focus", "lane:ci", "--quote", "focus the ci lane"]) == 0
    assert ledger.freezes == [("demo", "focus", "lane:ci", {"by": MASTER, "reason": "", "quote": "focus the ci lane"})]


def test_the_master_without_the_operators_words_is_refused(swarm, monkeypatch, capsys):
    _, ledger = swarm
    acting(monkeypatch, MASTER, "demo")
    assert cli.main(["demo", "focus", "plans/a"]) == 1
    assert ledger.freezes == []
    assert capsys.readouterr().err == (
        "swarm: below full autonomy the master writes a focus only with the operator's words: pass them with --quote\n"
    )


@pytest.mark.feature("swarm-freeze-expiry")
def test_only_the_operator_writes_a_focus_living_past_seven_days(
    swarm: tuple[RedisStore, Any], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _, ledger = swarm
    written: list[int] = []
    ledger.freeze = lambda slug, verb, target, by, words: written.append(words.ttl_ms)
    acting(monkeypatch, MASTER, "demo")
    assert cli.main(["demo", "focus", "plans/a", "--quote", "hold it", "--ttl", "30d"]) == 1
    assert written == []
    assert ttl.REFUSAL in capsys.readouterr().err
    acting(monkeypatch)
    assert cli.main(["demo", "focus", "plans/a", "--ttl", "30d"]) == 0
    assert written == [30 * ttl.DAY_MS]


@pytest.mark.parametrize("verb", ["focus", "unfreeze"])
def test_the_master_at_full_autonomy_writes_each_verb_under_its_own_name(swarm, monkeypatch, capsys, verb):
    store, ledger = swarm
    store.update("demo", autonomy="full")
    acting(monkeypatch, MASTER, "demo")
    assert cli.main(["demo", verb, "plans/a", "--reason", "ship first"]) == 0
    assert ledger.freezes == [("demo", verb, "plans/a", {"by": MASTER, "reason": "ship first", "quote": ""})]
    assert json.loads(capsys.readouterr().out) == {verb: "plans/a", "by": MASTER}


@pytest.mark.parametrize("autonomy", ["manual", "assist", "delegate"])
@pytest.mark.parametrize("verb", ["focus", "unfreeze"])
def test_the_master_below_full_autonomy_without_a_quote_is_refused(swarm, monkeypatch, capsys, autonomy, verb):
    store, ledger = swarm
    store.update("demo", autonomy=autonomy)
    acting(monkeypatch, MASTER, "demo")
    assert cli.main(["demo", verb, "plans/a"]) == 1
    assert ledger.freezes == []
    assert capsys.readouterr().err == (
        "swarm: below full autonomy the master writes a focus only with the operator's words: pass them with --quote\n"
    )


@pytest.mark.feature("swarm-focus")
def test_the_deleted_freeze_verb_is_an_unknown_command(
    swarm: tuple[RedisStore, Any], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _, ledger = swarm
    acting(monkeypatch)
    with pytest.raises(SystemExit) as refused:
        cli.main(["demo", "freeze", "plans/a"])
    assert refused.value.code == 2
    assert "invalid choice: 'freeze'" in capsys.readouterr().err
    assert ledger.freezes == []


def test_an_engineers_focus_command_is_refused(
    swarm: tuple[RedisStore, Any], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _, ledger = swarm
    acting(monkeypatch, ENGINEER, "demo")
    assert cli.main(["demo", "focus", "plans/a", "--quote", "focus it"]) == 1
    assert ledger.freezes == []
    assert capsys.readouterr().err == (
        f"swarm: only the operator or a live master of any swarm uses the controls of swarm demo, and {ENGINEER} is neither\n"
    )


@pytest.mark.parametrize("verb", ["focus", "unfreeze"])
def test_the_dispatcher_at_full_autonomy_writes_each_verb_under_its_own_name(swarm, monkeypatch, capsys, verb):
    store, ledger = swarm
    store.update("demo", autonomy="full")
    acting(monkeypatch, DISPATCHER, "demo")
    assert cli.main(["demo", verb, "plans/a", "--reason", "ship first"]) == 0
    assert ledger.freezes == [("demo", verb, "plans/a", {"by": DISPATCHER, "reason": "ship first", "quote": ""})]
    assert json.loads(capsys.readouterr().out) == {verb: "plans/a", "by": DISPATCHER}


@pytest.mark.parametrize("autonomy", ["manual", "assist", "delegate"])
@pytest.mark.parametrize("verb", ["focus", "unfreeze"])
def test_the_dispatcher_below_full_autonomy_is_refused(swarm, monkeypatch, capsys, autonomy, verb):
    store, ledger = swarm
    store.update("demo", autonomy=autonomy)
    acting(monkeypatch, DISPATCHER, "demo")
    assert cli.main(["demo", verb, "plans/a", "--quote", "freeze it"]) == 1
    assert ledger.freezes == []
    assert capsys.readouterr().err == (
        f"swarm: the dispatcher of swarm demo writes a focus only at full autonomy, and its autonomy is {autonomy}\n"
    )


def test_a_finished_dispatcher_is_refused(swarm, monkeypatch, capsys):
    store, ledger = swarm
    store.update("demo", autonomy="full")
    store.put_agent("demo", AgentRecord(DISPATCHER, "dispatch", "dispatcher", state="finished"))
    assert [a.state for a in store.agents("demo") if a.name == DISPATCHER] == ["finished"]
    acting(monkeypatch, DISPATCHER, "demo")
    assert cli.main(["demo", "focus", "plans/a"]) == 1
    assert ledger.freezes == []
    assert capsys.readouterr().err == (
        f"swarm: only the operator or a live master of any swarm uses the controls of swarm demo, and {DISPATCHER} is neither\n"
    )


def test_the_freeze_writer_of_a_full_autonomy_dispatcher_is_its_live_agent_name(swarm, monkeypatch):
    store, _ = swarm
    store.update("demo", autonomy="full")
    acting(monkeypatch, DISPATCHER, "demo")
    assert clearance.freezer(store, "demo", Who.from_env()) == DISPATCHER


def test_the_dispatcher_pinned_by_its_swarm_name_writes_at_full_autonomy(swarm, monkeypatch):
    store, ledger = swarm
    store.update("demo", autonomy="full")
    acting(monkeypatch, DISPATCHER, naming.swarm_name(store.ensure_code("demo").code))
    assert cli.main(["demo", "focus", "plans/a"]) == 0
    assert ledger.freezes == [("demo", "focus", "plans/a", {"by": DISPATCHER, "reason": "", "quote": ""})]


def test_the_dispatcher_of_another_swarm_is_refused(swarm, monkeypatch, capsys):
    store, ledger = swarm
    store.update("demo", autonomy="full")
    acting(monkeypatch, DISPATCHER, "other")
    assert cli.main(["demo", "focus", "plans/a"]) == 1
    assert ledger.freezes == []
    assert capsys.readouterr().err == (
        f"swarm: only the operator or a live master of any swarm uses the controls of swarm demo, and {DISPATCHER} is neither\n"
    )


@pytest.mark.parametrize("name", [ENGINEER, CI, PLANNER])
@pytest.mark.parametrize("verb", ["focus", "unfreeze"])
def test_every_lane_agent_at_full_autonomy_is_still_refused(swarm, monkeypatch, capsys, name, verb):
    store, ledger = swarm
    store.update("demo", autonomy="full")
    acting(monkeypatch, name, "demo")
    assert cli.main(["demo", verb, "plans/a", "--quote", "freeze it"]) == 1
    assert ledger.freezes == []
    assert capsys.readouterr().err == (
        f"swarm: only the operator or a live master of any swarm uses the controls of swarm demo, and {name} is neither\n"
    )


@pytest.mark.parametrize(
    "verb, by, fields, op",
    [
        ("focus", None, {}, {"op": "freeze_set", "verb": "focus", "target": "plans/a"}),
        (
            "focus",
            MASTER,
            {"reason": "ship", "quote": "focus on a"},
            {
                "op": "freeze_set",
                "verb": "focus",
                "target": "plans/a",
                "by": MASTER,
                "reason": "ship",
                "quote": "focus on a",
            },
        ),
        ("unfreeze", "dispatcher", {}, {"op": "freeze_clear", "target": "plans/a", "by": "dispatcher"}),
        ("unfreeze", None, {"reason": "done"}, {"op": "freeze_clear", "target": "plans/a", "reason": "done"}),
    ],
)
def test_the_client_sends_one_freeze_op(monkeypatch, verb, by, fields, op):
    sent = []
    monkeypatch.setattr(LedgerClient, "_call", lambda self, slug, ops: sent.append((slug, ops)))
    LedgerClient().freeze("demo", verb, "plans/a", by=by, words=FreezeWords(**fields))
    [(slug, [written])] = sent
    assert slug == "demo"
    assert written.pop("id").startswith(op["op"] + "-")
    assert written == op


def test_status_lists_each_active_focus(
    env: tuple[Any, Any, Any],  # noqa: F811
    capsys: pytest.CaptureFixture[str],
) -> None:
    _, ledger, _ = env
    run("sw", "create", "--repo", "/repo")
    state = ledger.state
    ledger.state = lambda slug: {
        **state(slug),
        "freezes": [{"id": "f1", "verb": "focus", "target": "lane:ci", "by": "operator", "at": 0, "reason": "ship"}],
    }
    capsys.readouterr()
    run("sw", "status")
    assert "focus  lane:ci  by operator  at 1970-01-01T00:00Z  ship" in capsys.readouterr().out.splitlines()


@pytest.mark.feature("swarm-operator-focus-hold")
def test_the_focus_command_passes_a_lock_claim_and_takes_no_author_override(swarm, monkeypatch, capsys) -> None:
    _, ledger = swarm
    acting(monkeypatch)
    assert cli.main(["demo", "focus", "plans/a", "--quote", "his words here", "--lock", "on"]) == 0
    assert ledger.freezes == [
        ("demo", "focus", "plans/a", {"by": None, "reason": "", "quote": "his words here", "lock": "on"})
    ]
    assert json.loads(capsys.readouterr().out) == {"focus": "plans/a", "by": "operator", "lock": "on"}
    for flags in (["--as-by", MASTER], ["--as-at", "1700000000000"], ["--lock", "maybe"]):
        with pytest.raises(SystemExit):
            cli.build_parser().parse_args(["demo", "focus", "plans/a", *flags])
