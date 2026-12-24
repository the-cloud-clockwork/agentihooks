"""Who may change seat knowledge through scripts.swarm.cli: canon, retirement and the swarm culture belong to the
master and the operator, and a worker or a caller the swarm does not know is refused before anything is written."""

import argparse
import ast
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.inbox.seats import SwarmCulture
from scripts.swarm import cli, instruction_cli, learned_cli, store
from scripts.swarm.store import AgentRecord, SwarmError
from tests.helpers.seat import SLUG, seat_agent
from tests.swarm.test_cli import env, run  # noqa: F401

pytestmark = pytest.mark.unit

MASTER, SLAVE, ENGINEER = "master@a1b2c3-0001", "slave@a1b2c3-0001", "engineer@a1b2c3-0001"
REFUSED = [ENGINEER, "engineer@unknown-0001", "master@unknown-0001"]
IDS = ["worker", "unknown worker name", "unknown master name"]
STRANGERS: list[dict[str, Any]] = [*({"by": name} for name in REFUSED), {"by": ""}, {}]
LAW = "caps stay at four because the operator said so"
SECOND_LAW = "merges go through the queue because the operator said so"
WORDS = 'the operator typed: "caps stay at four"'
CANON = ("promote", "eng-1", "1", "canon", "--reason", "kept", "--warrant", WORDS)
RETIRE = ("retire", "eng-1", "1", "--reason", "stale")
DEMOTE = ("demote", "eng-1", "1", "data", "--reason", "one incident")
CULTURE = "say it plainly\n"


def _swarm(seated: tuple[Any, Any, Any], capsys: pytest.CaptureFixture[str]) -> Any:
    swarm, ledger, _ = seated
    run("sw", "create", "--repo", "/repo")
    run("sw", "start")
    seat_agent(swarm, ledger, SLUG, "t1")
    run("sw", "--as", ENGINEER, "learned", LAW)
    capsys.readouterr()
    return swarm


def _slave(swarm: Any) -> None:
    swarm.put_agent(SLUG, AgentRecord(SLAVE, store.SLAVE, "", seat=f"slave@{SLUG}"))
    swarm.seats.occupy(f"slave@{SLUG}", SLAVE, at=1)


def _file(folder: Path, text: str) -> str:
    path = folder / "culture.md"
    path.write_text(text)
    return str(path)


@pytest.mark.feature("seat-knowledge-authority")
@pytest.mark.parametrize("caller", REFUSED, ids=IDS)
def test_a_worker_or_an_unknown_caller_may_not_promote_a_note_to_canon(
    env: tuple[Any, Any, Any],  # noqa: F811
    capsys: pytest.CaptureFixture[str],
    caller: str,
) -> None:
    swarm = _swarm(env, capsys)
    before = swarm.memory.learned("eng-1@sw")

    assert run("sw", "--as", caller, *CANON) == 1

    assert capsys.readouterr().err == f"swarm: {cli.ONLY_MASTER_CANON}\n"
    assert swarm.memory.learned("eng-1@sw") == before


@pytest.mark.feature("seat-knowledge-authority")
@pytest.mark.parametrize("caller", REFUSED, ids=IDS)
def test_a_worker_or_an_unknown_caller_may_not_retire_a_note(
    env: tuple[Any, Any, Any],  # noqa: F811
    capsys: pytest.CaptureFixture[str],
    caller: str,
) -> None:
    swarm = _swarm(env, capsys)
    before = swarm.memory.learned("eng-1@sw")

    assert run("sw", "--as", caller, *RETIRE) == 1

    assert capsys.readouterr().err == f"swarm: {cli.ONLY_MASTER_RETIRE}\n"
    assert swarm.memory.learned("eng-1@sw") == before


@pytest.mark.feature("seat-knowledge-authority")
@pytest.mark.parametrize("caller", REFUSED, ids=IDS)
@pytest.mark.parametrize("action", ["set", "add"])
def test_a_worker_or_an_unknown_caller_may_not_change_the_culture(
    env: tuple[Any, Any, Any],  # noqa: F811
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
    caller: str,
    action: str,
) -> None:
    swarm = _swarm(env, capsys)
    swarm.culture.set("sw", CULTURE, by="operator")
    change = _file(tmp_path, "- shout\n") if action == "set" else "shout"

    assert run("sw", "--as", caller, "culture", action, change) == 1

    assert capsys.readouterr().err == f"swarm: {cli.ONLY_MASTER_CULTURE}\n"
    assert swarm.culture.get("sw") == CULTURE


@pytest.mark.feature("culture-write-authority")
@pytest.mark.parametrize("caller", STRANGERS, ids=[*IDS, "an empty caller", "no caller"])
@pytest.mark.parametrize("write,change", [("set", "- shout\n"), ("add", "shout")])
def test_the_store_refuses_a_culture_write_by_anyone_but_a_master_or_the_operator(
    env: tuple[Any, Any, Any],  # noqa: F811
    capsys: pytest.CaptureFixture[str],
    caller: dict[str, Any],
    write: str,
    change: str,
) -> None:
    swarm = _swarm(env, capsys)
    swarm.redis.set(swarm.culture.key("sw"), CULTURE)

    with pytest.raises(SwarmError) as refused:
        getattr(swarm.culture, write)("sw", change, **caller)

    assert str(refused.value) == "only the master or the operator changes the swarm culture"
    assert swarm.culture.get("sw") == CULTURE


@pytest.mark.feature("culture-write-authority")
@pytest.mark.parametrize("caller", ["operator", MASTER, SLAVE], ids=["the operator", "the master", "the slave"])
def test_the_store_lets_the_operator_the_master_and_the_slave_change_the_culture(
    env: tuple[Any, Any, Any],  # noqa: F811
    capsys: pytest.CaptureFixture[str],
    caller: str,
) -> None:
    swarm = _swarm(env, capsys)
    _slave(swarm)
    named: dict[str, Any] = {"by": caller}

    swarm.culture.set("sw", CULTURE, **named)
    swarm.culture.add("sw", "keep it short", **named)

    assert swarm.culture.get("sw") == f"{CULTURE}- keep it short\n"


@pytest.mark.feature("culture-write-authority")
def test_the_store_refuses_a_slave_that_has_finished(
    env: tuple[Any, Any, Any],  # noqa: F811
    capsys: pytest.CaptureFixture[str],
) -> None:
    swarm = _swarm(env, capsys)
    swarm.redis.set(swarm.culture.key("sw"), CULTURE)
    swarm.put_agent(SLUG, AgentRecord(SLAVE, store.SLAVE, "", seat=f"slave@{SLUG}", state="finished"))

    with pytest.raises(SwarmError) as refused:
        swarm.culture.set("sw", "- shout\n", by=SLAVE)

    assert str(refused.value) == "only the master or the operator changes the swarm culture"
    assert swarm.culture.get("sw") == CULTURE


@pytest.mark.feature("culture-write-authority")
def test_a_culture_built_with_no_store_has_no_swarm_to_ask_and_checks_nothing() -> None:
    import fakeredis

    culture = SwarmCulture(fakeredis.FakeRedis(decode_responses=True))

    culture.set("sw", CULTURE)
    culture.add("sw", "keep it short", by=ENGINEER)

    assert culture.admit is None
    assert culture.get("sw") == f"{CULTURE}- keep it short\n"


@pytest.mark.feature("culture-write-authority")
@pytest.mark.parametrize("write,change", [("set", "- shout\n"), ("add", "shout")])
def test_a_write_that_names_no_caller_asks_the_check_with_an_empty_name(write: str, change: str) -> None:
    asked: list[tuple[str, str]] = []

    def admit(slug: str, by: str) -> None:
        asked.append((slug, by))
        raise SwarmError("asked")

    with pytest.raises(SwarmError, match="asked"):
        getattr(SwarmCulture(None, admit), write)("sw", change)

    assert asked == [("sw", "")]


@pytest.mark.feature("culture-write-authority")
def test_the_culture_command_hands_no_name_on_when_it_only_shows(
    env: tuple[Any, Any, Any],  # noqa: F811
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _swarm(env, capsys)
    handed: list[str] = []
    real = instruction_cli.culture

    def spied(store: Any, args: Any, read: Any, by: str) -> None:
        handed.append(by)
        real(store, args, read, by)

    monkeypatch.setattr(instruction_cli, "culture", spied)

    assert run("sw", "--as", ENGINEER, "culture", "show") == 0
    assert handed == [""]


@pytest.mark.feature("culture-write-authority")
def test_the_culture_function_hands_an_empty_name_on_by_default() -> None:
    handed: list[str] = []

    def keep(slug: str, text: str, *, by: str, ttl_ms: int | None = None, operator: bool = False) -> tuple[()]:
        handed.append(by)
        return ()

    held: Any = SimpleNamespace(culture=SimpleNamespace(set=keep), config=lambda slug: None)
    instruction_cli.culture(held, argparse.Namespace(slug="sw", action="set", file="culture.md"), lambda *_: CULTURE)

    assert handed == [""]


@pytest.mark.feature("culture-write-authority")
@pytest.mark.parametrize(
    "caller,name",
    [(("--as", MASTER), MASTER), (("--as", SLAVE), SLAVE), ((), "operator")],
    ids=["the master", "the slave", "the operator"],
)
@pytest.mark.parametrize("action", ["set", "add"])
def test_the_culture_command_hands_the_name_its_check_returned_to_the_store(
    env: tuple[Any, Any, Any],  # noqa: F811
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caller: tuple[str, ...],
    name: str,
    action: str,
) -> None:
    swarm = _swarm(env, capsys)
    _slave(swarm)
    monkeypatch.delenv("AGENTIHOOKS_AGENT_NAME", raising=False)
    handed: list[str] = []
    real = getattr(SwarmCulture, action)

    def spied(self: Any, *given: Any, by: str = "", **more: Any) -> Any:
        handed.append(by)
        return real(self, *given, by=by, **more)

    monkeypatch.setattr(SwarmCulture, action, spied)
    change = _file(tmp_path, CULTURE) if action == "set" else "keep it short"

    assert run("sw", *caller, "culture", action, change) == 0
    assert handed == [name]


@pytest.mark.feature("seat-knowledge-authority")
@pytest.mark.parametrize("caller", REFUSED, ids=IDS)
def test_everyone_may_read_the_culture(
    env: tuple[Any, Any, Any],  # noqa: F811
    capsys: pytest.CaptureFixture[str],
    caller: str,
) -> None:
    swarm = _swarm(env, capsys)
    swarm.culture.set("sw", CULTURE, by="operator")

    assert run("sw", "--as", caller, "culture", "show") == 0

    assert capsys.readouterr().out == CULTURE


@pytest.mark.feature("seat-knowledge-authority")
def test_the_master_promotes_to_canon_retires_and_changes_the_culture_under_its_own_name(
    env: tuple[Any, Any, Any],  # noqa: F811
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    swarm = _swarm(env, capsys)

    assert run("sw", "--as", MASTER, *CANON) == 0
    assert run("sw", "--as", MASTER, *RETIRE) == 0
    assert run("sw", "--as", MASTER, "culture", "set", _file(tmp_path, CULTURE)) == 0
    assert run("sw", "--as", MASTER, "culture", "add", "keep it short") == 0

    (note,) = swarm.memory.learned("eng-1@sw")
    assert (note["promotions"][0]["by"], note["retired"]["by"]) == (MASTER, MASTER)
    assert swarm.culture.get("sw") == f"{CULTURE}- keep it short\n"


@pytest.mark.feature("swarm-canon-promotion-authority")
@pytest.mark.parametrize(
    "caller",
    [ENGINEER, SLAVE, MASTER, "operator"],
    ids=["worker refused", "slave accepted", "master accepted", "operator accepted"],
)
def test_only_the_master_its_slave_or_operator_promotes_to_canon(
    env: tuple[Any, Any, Any],  # noqa: F811
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    caller: str,
) -> None:
    swarm = _swarm(env, capsys)
    _slave(swarm)
    monkeypatch.delenv("AGENTIHOOKS_AGENT_NAME", raising=False)
    before = swarm.memory.learned("eng-1@sw")

    result = run("sw", "--as", caller, *CANON)

    if caller == ENGINEER:
        assert result == 1
        assert capsys.readouterr().err == f"swarm: {cli.ONLY_MASTER_CANON}\n"
        assert swarm.memory.learned("eng-1@sw") == before
    else:
        assert result == 0
        (note,) = swarm.memory.learned("eng-1@sw")
        assert note["maturity"] == "canon"
        assert note["promotions"][0]["by"] == caller


@pytest.mark.feature("seat-knowledge-authority")
def test_the_slave_retires_and_changes_the_culture_under_its_own_name(
    env: tuple[Any, Any, Any],  # noqa: F811
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    swarm = _swarm(env, capsys)
    _slave(swarm)

    assert run("sw", "--as", MASTER, *CANON) == 0
    assert run("sw", "--as", SLAVE, *RETIRE) == 0
    assert run("sw", "--as", SLAVE, "culture", "set", _file(tmp_path, CULTURE)) == 0
    assert run("sw", "--as", SLAVE, "culture", "add", "keep it short") == 0
    assert run("sw", "--as", SLAVE, "learned", SECOND_LAW, "--maturity", "canon", "--warrant", WORDS) == 0

    (note,) = swarm.memory.learned("eng-1@sw")
    assert (note["promotions"][0]["by"], note["retired"]["by"]) == (MASTER, SLAVE)
    assert swarm.culture.get("sw") == f"{CULTURE}- keep it short\n"
    (law,) = swarm.memory.learned(f"slave@{SLUG}")
    assert (law["text"], law["maturity"], law["warrant"], law["occupant"]) == (SECOND_LAW, "canon", WORDS, SLAVE)


@pytest.mark.feature("seat-knowledge-authority")
def test_the_slave_prunes_learned_notes_like_its_master(
    env: tuple[Any, Any, Any],  # noqa: F811
    capsys: pytest.CaptureFixture[str],
) -> None:
    swarm = _swarm(env, capsys)
    _slave(swarm)

    assert run("sw", "--as", SLAVE, "learned", "--prune") == 0
    assert run("sw", "--as", MASTER, "learned", "--prune") == 0


@pytest.mark.feature("seat-knowledge-authority")
def test_only_the_master_checks_name_the_lanes_that_count_as_a_master() -> None:
    functions = [node for node in ast.parse(Path(cli.__file__).read_text()).body if isinstance(node, ast.FunctionDef)]
    naming = {
        function.name.removeprefix("x_").partition("__mutmut_")[0]
        for function in functions
        if any(isinstance(node, ast.Name) and node.id == "MASTER_LANES" for node in ast.walk(function))
    }

    assert naming == {
        "_hotfix_master",
        "_master_or_operator",
        "cmd_culture",
        "cmd_demote",
        "cmd_learned",
        "cmd_promote",
        "cmd_renew",
        "cmd_restore_decision",
        "cmd_retire",
    }


@pytest.mark.feature("seat-knowledge-authority")
@pytest.mark.parametrize("caller", REFUSED, ids=IDS)
def test_a_worker_or_an_unknown_caller_may_not_demote_a_note(
    env: tuple[Any, Any, Any],  # noqa: F811
    capsys: pytest.CaptureFixture[str],
    caller: str,
) -> None:
    swarm = _swarm(env, capsys)
    before = swarm.memory.learned("eng-1@sw")

    assert run("sw", "--as", caller, *DEMOTE) == 1

    assert capsys.readouterr().err == f"swarm: {learned_cli.ONLY_MASTER_DEMOTE}\n"
    assert swarm.memory.learned("eng-1@sw") == before


@pytest.mark.feature("seat-knowledge-authority")
def test_the_master_demotes_a_note_under_its_own_name(
    env: tuple[Any, Any, Any],  # noqa: F811
    capsys: pytest.CaptureFixture[str],
) -> None:
    swarm = _swarm(env, capsys)

    assert run("sw", "--as", MASTER, *DEMOTE) == 0

    assert swarm.memory.learned("eng-1@sw")[0]["demotions"][0]["by"] == MASTER


@pytest.mark.feature("seat-knowledge-authority")
def test_the_slave_demotes_a_note_under_its_own_name(
    env: tuple[Any, Any, Any],  # noqa: F811
    capsys: pytest.CaptureFixture[str],
) -> None:
    swarm = _swarm(env, capsys)
    _slave(swarm)

    assert run("sw", "--as", SLAVE, *DEMOTE) == 0

    assert swarm.memory.learned("eng-1@sw")[0]["demotions"][0]["by"] == SLAVE


@pytest.mark.feature("seat-knowledge-authority")
def test_the_operator_demotes_a_note_under_its_own_name(
    env: tuple[Any, Any, Any],  # noqa: F811
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    swarm = _swarm(env, capsys)
    monkeypatch.delenv("AGENTIHOOKS_AGENT_NAME", raising=False)

    assert run("sw", *DEMOTE) == 0

    assert swarm.memory.learned("eng-1@sw")[0]["demotions"][0]["by"] == "operator"


@pytest.mark.feature("seat-knowledge-authority")
def test_the_operator_promotes_to_canon_retires_and_changes_the_culture_as_the_operator(
    env: tuple[Any, Any, Any],  # noqa: F811
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    swarm = _swarm(env, capsys)
    monkeypatch.delenv("AGENTIHOOKS_AGENT_NAME", raising=False)

    assert run("sw", *CANON) == 0
    assert run("sw", *RETIRE) == 0
    assert run("sw", "culture", "set", _file(tmp_path, CULTURE)) == 0
    assert run("sw", "culture", "add", "keep it short") == 0

    (note,) = swarm.memory.learned("eng-1@sw")
    assert (note["promotions"][0]["by"], note["retired"]["by"]) == ("operator", "operator")
    assert swarm.culture.get("sw") == f"{CULTURE}- keep it short\n"


@pytest.mark.feature("seat-knowledge-authority")
@pytest.mark.parametrize(
    "caller,by",
    [(("--as", ENGINEER), ENGINEER), (("--as", SLAVE), SLAVE), ((), "operator")],
    ids=["worker", "slave", "operator"],
)
def test_a_promotion_below_canon_stays_open_and_keeps_who_made_it(
    env: tuple[Any, Any, Any],  # noqa: F811
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    caller: tuple[str, ...],
    by: str,
) -> None:
    swarm = _swarm(env, capsys)
    monkeypatch.delenv("AGENTIHOOKS_AGENT_NAME", raising=False)

    assert run("sw", *caller, "promote", "eng-1", "1", "insight", "--reason", "held twice") == 0

    (note,) = swarm.memory.learned("eng-1@sw")
    assert (note["maturity"], note["promotions"][0]["by"]) == ("insight", by)


@pytest.mark.feature("seat-knowledge-authority")
def test_the_three_refusals_keep_their_words() -> None:
    assert cli.ONLY_MASTER_CANON == "only the master or the operator makes a learned note canon"
    assert cli.ONLY_MASTER_RETIRE == "only the master or the operator retires a learned note"
    assert cli.ONLY_MASTER_CULTURE == "only the master or the operator changes the swarm culture"
