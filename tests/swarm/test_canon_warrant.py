"""Canon only with a warrant: the refusal, the stored field and the learned and promote commands."""

import argparse
import json
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.inbox import warrant
from scripts.inbox.seats import SeatError, SeatMemory
from scripts.swarm import cli, learned_cli, prompt, troubleshooting_crew
from tests.helpers.seat import SLUG, seat_agent
from tests.swarm.test_cli import env, run  # noqa: F401

WORDS = 'the operator typed: "caps stay at four"'
SPACED = '  the operator typed:\n\t"caps stay   at four"  '
LAW = "caps stay at four because the operator said so"
ENGINEER, MASTER = "engineer@a1b2c3-0001", "master@a1b2c3-0001"
RAISES_ONLY = "learned note 1 is already canon; promote only raises it"


@pytest.fixture
def memory() -> SeatMemory:
    import fakeredis

    return SeatMemory(fakeredis.FakeRedis(decode_responses=True))


def _swarm(seated: tuple[Any, Any, Any]) -> Any:
    swarm, ledger, _ = seated
    run("sw", "create", "--repo", "/repo")
    run("sw", "start")
    seat_agent(swarm, ledger, SLUG, "t1")
    return swarm


@pytest.mark.feature("canon-warrant")
def test_clean_collapses_every_run_of_whitespace_and_trims_the_ends() -> None:
    assert warrant.clean(SPACED) == WORDS
    assert warrant.clean(" \n\t ") == ""


@pytest.mark.feature("canon-warrant")
def test_a_canon_note_is_refused_without_a_warrant_and_stands_with_one() -> None:
    assert warrant.refusal("canon", "") == warrant.NEEDED
    assert warrant.refusal("canon", WORDS) == ""


@pytest.mark.feature("canon-warrant")
@pytest.mark.parametrize("maturity", ["data", "note", "insight"])
def test_a_note_below_canon_is_refused_a_warrant_and_stands_without_one(maturity: str) -> None:
    assert warrant.refusal(maturity, WORDS) == warrant.ONLY_CANON
    assert warrant.refusal(maturity, "") == ""


@pytest.mark.feature("canon-warrant")
def test_a_canon_note_stores_its_warrant_and_a_plain_note_keeps_its_fields_and_end(memory: SeatMemory) -> None:
    memory.learn("master@sw", "master", LAW, 1, "canon", warrant=WORDS)
    memory.learn("master@sw", "master", "an unrelated figure because it was measured", 2)
    assert memory.learned("master@sw") == [
        {"occupant": "master", "text": LAW, "at": 1, "maturity": "canon", "warrant": WORDS},
        {
            "occupant": "master",
            "text": "an unrelated figure because it was measured",
            "at": 2,
            "maturity": "note",
            "ends_at": 2 + 7 * 86_400_000,
        },
    ]


@pytest.mark.feature("canon-warrant")
def test_promote_to_canon_stores_the_warrant_beside_its_step(memory: SeatMemory) -> None:
    memory.learn("eng-1@sw", "engineer", "lesson because it held", 1)
    entry = memory.promote("eng-1@sw", 1, "canon", "master", "always held", 5, warrant=WORDS)
    assert entry == memory.learned("eng-1@sw")[0]
    assert (entry["maturity"], entry["warrant"]) == ("canon", WORDS)
    assert entry["promotions"] == [{"from": "note", "to": "canon", "by": "master", "reason": "always held", "at": 5}]


@pytest.mark.feature("canon-warrant")
def test_promote_keeps_every_step_and_stores_no_warrant_below_canon(memory: SeatMemory) -> None:
    memory.learn("eng-1@sw", "engineer", "figure because measured", 1, "data")
    memory.promote("eng-1@sw", 1, "note", "ci", "read twice", 2)
    entry = memory.promote("eng-1@sw", 1, "insight", "ci", "held twice", 3)
    assert "warrant" not in entry
    entry = memory.promote("eng-1@sw", 1, "canon", "master", "always held", 4, warrant=WORDS)
    assert [(step["from"], step["to"], step["at"]) for step in entry["promotions"]] == [
        ("data", "note", 2),
        ("note", "insight", 3),
        ("insight", "canon", 4),
    ]


@pytest.mark.feature("canon-warrant")
def test_held_canon_with_no_warrant_takes_one_and_records_the_step(memory: SeatMemory) -> None:
    memory.learn("master@sw", "master", LAW, 1, "canon")
    entry = memory.promote("master@sw", 1, "canon", "master", "kept by the audit", 9, warrant=WORDS)
    assert entry == memory.learned("master@sw")[0]
    assert (entry["maturity"], entry["warrant"]) == ("canon", WORDS)
    assert entry["promotions"] == [
        {"from": "canon", "to": "canon", "by": "master", "reason": "kept by the audit", "at": 9}
    ]


@pytest.mark.feature("canon-warrant")
def test_held_canon_that_carries_a_warrant_refuses_another(memory: SeatMemory) -> None:
    memory.learn("master@sw", "master", LAW, 1, "canon", warrant=WORDS)
    with pytest.raises(SeatError, match=RAISES_ONLY):
        memory.promote("master@sw", 1, "canon", "master", "again", 9, warrant="other words")
    assert memory.learned("master@sw")[0]["warrant"] == WORDS


@pytest.mark.feature("canon-warrant")
def test_held_canon_refuses_a_promote_that_brings_no_warrant(memory: SeatMemory) -> None:
    memory.learn("master@sw", "master", LAW, 1, "canon")
    with pytest.raises(SeatError, match=RAISES_ONLY):
        memory.promote("master@sw", 1, "canon", "master", "again", 9)
    assert "promotions" not in memory.learned("master@sw")[0]


@pytest.mark.feature("canon-warrant")
def test_retired_canon_takes_no_warrant(memory: SeatMemory) -> None:
    memory.learn("master@sw", "master", LAW, 1, "canon")
    memory.retire("master@sw", 1, "master", "stale", 2)
    with pytest.raises(SeatError, match=f"^{RAISES_ONLY}$"):
        memory.promote("master@sw", 1, "canon", "master", "kept", 3, warrant=WORDS)
    assert "warrant" not in memory.learned("master@sw")[0]


@pytest.mark.feature("canon-warrant")
def test_a_warrant_never_lowers_a_note_or_skips_the_reason(memory: SeatMemory) -> None:
    memory.learn("master@sw", "master", LAW, 1, "canon")
    with pytest.raises(SeatError, match="learned note 1 is already canon; promote only raises it"):
        memory.promote("master@sw", 1, "insight", "master", "down", 9, warrant=WORDS)
    with pytest.raises(SeatError, match="a promotion needs a reason"):
        memory.promote("master@sw", 1, "canon", "master", "  ", 9, warrant=WORDS)
    assert memory.learned("master@sw") == [{"occupant": "master", "text": LAW, "at": 1, "maturity": "canon"}]


@pytest.mark.feature("canon-warrant")
def test_the_master_writes_canon_only_with_a_warrant(
    env: tuple[Any, Any, Any],  # noqa: F811
    capsys: pytest.CaptureFixture[str],
) -> None:
    swarm = _swarm(env)
    capsys.readouterr()
    assert run("sw", "--as", MASTER, "learned", LAW, "--maturity", "canon") == 1
    assert capsys.readouterr().err == f"swarm: {warrant.NEEDED}\n"
    assert run("sw", "--as", MASTER, "learned", LAW, "--maturity", "canon", "--warrant", " \t ") == 1
    assert capsys.readouterr().err == f"swarm: {warrant.NEEDED}\n"
    assert swarm.memory.learned("master@sw") == []
    assert run("sw", "--as", MASTER, "learned", LAW, "--maturity", "canon", "--warrant", SPACED) == 0
    printed = json.loads(capsys.readouterr().out)
    assert (printed["seat"], printed["maturity"], printed["warrant"]) == ("master@sw", "canon", WORDS)
    (note,) = swarm.memory.learned("master@sw")
    assert (note["maturity"], note["warrant"]) == ("canon", WORDS)


@pytest.mark.feature("canon-warrant")
@pytest.mark.parametrize("maturity", ["data", "note", "insight"])
def test_learned_refuses_a_warrant_on_a_note_below_canon_and_prints_none_without_one(
    env: tuple[Any, Any, Any],  # noqa: F811
    capsys: pytest.CaptureFixture[str],
    maturity: str,
) -> None:
    swarm = _swarm(env)
    capsys.readouterr()
    lesson = "lesson one because it held"
    assert run("sw", "--as", ENGINEER, "learned", lesson, "--maturity", maturity, "--warrant", WORDS) == 1
    assert capsys.readouterr().err == f"swarm: {warrant.ONLY_CANON}\n"
    assert swarm.memory.learned("eng-1@sw") == []
    assert run("sw", "--as", ENGINEER, "learned", lesson, "--maturity", maturity) == 0
    assert "warrant" not in json.loads(capsys.readouterr().out)
    assert "warrant" not in swarm.memory.learned("eng-1@sw")[0]


@pytest.mark.feature("canon-warrant")
def test_promote_to_canon_is_refused_without_a_warrant_and_accepted_with_one(
    env: tuple[Any, Any, Any],  # noqa: F811
    capsys: pytest.CaptureFixture[str],
) -> None:
    swarm = _swarm(env)
    run("sw", "--as", ENGINEER, "learned", "lesson one because it held")
    capsys.readouterr()
    assert run("sw", "--as", MASTER, "promote", "eng-1", "1", "canon", "--reason", "always held") == 1
    assert capsys.readouterr().err == f"swarm: {warrant.NEEDED}\n"
    blank = ("sw", "--as", MASTER, "promote", "eng-1", "1", "canon", "--reason", "always held", "--warrant", " \t ")
    assert run(*blank) == 1
    assert capsys.readouterr().err == f"swarm: {warrant.NEEDED}\n"
    assert swarm.memory.learned("eng-1@sw")[0]["maturity"] == "note"
    command = ("sw", "--as", MASTER, "promote", "eng-1", "1", "canon", "--reason", "always held", "--warrant", SPACED)
    assert run(*command) == 0
    assert json.loads(capsys.readouterr().out) == {
        "seat": "eng-1@sw",
        "number": 1,
        "maturity": "canon",
        "warrant": WORDS,
    }
    assert swarm.memory.learned("eng-1@sw")[0]["warrant"] == WORDS


@pytest.mark.feature("canon-warrant")
def test_promote_below_canon_refuses_a_warrant_and_prints_its_three_fields_without_one(
    env: tuple[Any, Any, Any],  # noqa: F811
    capsys: pytest.CaptureFixture[str],
) -> None:
    swarm = _swarm(env)
    run("sw", "--as", ENGINEER, "learned", "lesson one because it held")
    capsys.readouterr()
    command = ("sw", "--as", ENGINEER, "promote", "eng-1", "1", "insight", "--reason", "held twice")
    assert run(*command, "--warrant", WORDS) == 1
    assert capsys.readouterr().err == f"swarm: {warrant.ONLY_CANON}\n"
    assert swarm.memory.learned("eng-1@sw")[0]["maturity"] == "note"
    assert run(*command) == 0
    assert json.loads(capsys.readouterr().out) == {"seat": "eng-1@sw", "number": 1, "maturity": "insight"}


@pytest.mark.feature("canon-warrant")
def test_the_master_records_a_warrant_on_held_canon_once(
    env: tuple[Any, Any, Any],  # noqa: F811
    capsys: pytest.CaptureFixture[str],
) -> None:
    swarm = _swarm(env)
    swarm.memory.learn("eng-1@sw", "earlier", LAW, 1, "canon")
    capsys.readouterr()
    command = ("sw", "--as", MASTER, "promote", "eng-1", "1", "canon", "--reason", "kept by the audit")
    assert run(*command, "--warrant", WORDS) == 0
    assert json.loads(capsys.readouterr().out)["warrant"] == WORDS
    assert swarm.memory.learned("eng-1@sw")[0]["warrant"] == WORDS
    assert run(*command, "--warrant", "other words") == 1
    assert capsys.readouterr().err == f"swarm: {RAISES_ONLY}\n"
    assert swarm.memory.learned("eng-1@sw")[0]["warrant"] == WORDS


@pytest.mark.feature("canon-warrant")
def test_a_warrant_does_not_let_an_engineer_make_canon(
    env: tuple[Any, Any, Any],  # noqa: F811
    capsys: pytest.CaptureFixture[str],
) -> None:
    swarm = _swarm(env)
    run("sw", "--as", ENGINEER, "learned", "lesson one because it held")
    capsys.readouterr()
    command = ("sw", "--as", ENGINEER, "promote", "eng-1", "1", "canon", "--reason", "always", "--warrant", WORDS)
    assert run(*command) == 1
    assert capsys.readouterr().err == f"swarm: {cli.ONLY_MASTER_CANON}\n"
    assert run("sw", "--as", ENGINEER, "learned", LAW, "--maturity", "canon", "--warrant", WORDS) == 1
    assert capsys.readouterr().err == f"swarm: {cli.ONLY_MASTER_CANON}\n"
    assert [note["maturity"] for note in swarm.memory.learned("eng-1@sw")] == ["note"]


@pytest.mark.feature("canon-warrant")
def test_the_learn_command_prints_and_stores_the_cleaned_warrant(
    memory: SeatMemory, capsys: pytest.CaptureFixture[str]
) -> None:
    args = argparse.Namespace(text=LAW, maturity="canon")
    store: Any = SimpleNamespace(memory=memory)
    learned_cli.learn(store, "master@sw", "master", args, 5, SPACED)
    printed = json.loads(capsys.readouterr().out)
    assert {key: printed[key] for key in ("seat", "learned", "maturity", "warrant")} == {
        "seat": "master@sw",
        "learned": LAW,
        "maturity": "canon",
        "warrant": WORDS,
    }
    assert memory.learned("master@sw") == [
        {"occupant": "master", "text": LAW, "at": 5, "maturity": "canon", "warrant": WORDS}
    ]


@pytest.mark.feature("canon-warrant")
def test_the_promote_command_keeps_its_time_and_prints_the_note_with_its_warrant(
    memory: SeatMemory, capsys: pytest.CaptureFixture[str]
) -> None:
    memory.learn("eng-1@sw", "engineer", "lesson one because it held", 1)
    args = argparse.Namespace(number=1, maturity="canon", reason="always held", warrant=SPACED)
    store: Any = SimpleNamespace(memory=memory)
    learned_cli.promote(store, "eng-1@sw", "master", args, 7_000)
    assert json.loads(capsys.readouterr().out) == {
        "seat": "eng-1@sw",
        "number": 1,
        "maturity": "canon",
        "warrant": WORDS,
    }
    assert memory.learned("eng-1@sw")[0]["promotions"] == [
        {"from": "note", "to": "canon", "by": "master", "reason": "always held", "at": 7_000}
    ]


@pytest.mark.feature("canon-warrant")
def test_a_promotion_through_the_command_keeps_the_time_it_ran(
    env: tuple[Any, Any, Any],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    swarm = _swarm(env)
    run("sw", "--as", ENGINEER, "learned", "lesson one because it held")
    monkeypatch.setattr(cli, "now_ms", lambda: 7_000)
    command = ("sw", "--as", MASTER, "promote", "eng-1", "1", "canon", "--reason", "always held", "--warrant", WORDS)
    assert run(*command) == 0
    assert swarm.memory.learned("eng-1@sw")[0]["promotions"][0]["at"] == 7_000


@pytest.mark.feature("canon-warrant")
def test_the_master_prompt_names_the_warrant_a_canon_note_needs(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(prompt, "summary_lines", lambda slug: [])
    text = prompt.build_master("probe", "/repo", "master", {})
    assert (
        "Only you and the operator make a note canon, and only with --warrant \"<the operator's quoted words or the "
        'evidence that earned it>".'
    ) in text


@pytest.mark.feature("canon-warrant")
def test_the_refusals_keep_their_words() -> None:
    assert warrant.NEEDED == (
        "a canon note needs a warrant: pass the operator's quoted words or the evidence that earned it as --warrant"
    )
    assert warrant.ONLY_CANON == "only a canon note carries a warrant"


@pytest.mark.feature("canon-warrant")
def test_the_crew_canon_note_carries_the_operators_words_as_its_warrant() -> None:
    command = troubleshooting_crew.canon_note("demo", troubleshooting_crew.Crew(), WORDS)
    assert command[-4:] == ["--maturity", "canon", "--warrant", WORDS]
