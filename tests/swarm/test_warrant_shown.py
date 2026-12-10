"""The shown warrant: a canon note's warrant after its text from scripts.inbox.warrant in scripts.seat_brief.sources
and scripts.swarm.prompt, the six column listing of scripts.swarm.learned_cli and the learned forms that
hooks.context.context_recycle lets past the hard gate."""

from typing import Any

import pytest

from hooks.context import context_recycle
from scripts.inbox import note_age, warrant
from scripts.seat_brief import sources
from scripts.swarm import cli, learned_cli, prompt
from tests.helpers.seat import SLUG, seat_agent
from tests.swarm.test_cli import env, run  # noqa: F401

pytestmark = pytest.mark.unit

SEAT = "eng-1@sw"
DAY = note_age.DAY_MS
WORDS = 'the operator typed: "caps stay at four"'
LAW = "caps stay at four because the operator said so"
MASTER, ENGINEER = "master@a1b2c3-0001", "engineer@a1b2c3-0001"
ALLOWED = [[LAW], [LAW, "--maturity", "insight"], [LAW, "--maturity", "canon", "--warrant", WORDS]]
REFUSED = [
    [],
    [LAW, "--maturity"],
    [LAW, "--warrant", WORDS],
    [LAW, "--maturity", "canon", "--warrant"],
    [LAW, "--warrant", WORDS, "--maturity", "canon"],
    [LAW, "--maturity", "canon", "--reason", "kept"],
    [LAW, "--maturity", "canon", "--warrant", WORDS, "--all"],
    [LAW, "--maturity", "canon", "--warrant", WORDS, "--maturity", "canon"],
]


def _note(maturity: str, text: str, number: int, **fields: Any) -> dict[str, Any]:
    return {"maturity": maturity, "text": text, "number": number, "seat": SEAT, **fields}


@pytest.mark.feature("warrant-shown")
def test_shown_prints_the_warrant_after_the_text() -> None:
    assert warrant.shown({"text": "caps stay at four", "warrant": WORDS}) == f"caps stay at four (warrant: {WORDS})"


@pytest.mark.feature("warrant-shown")
@pytest.mark.parametrize("fields", [{}, {"warrant": ""}], ids=["no warrant", "empty warrant"])
def test_shown_is_the_bare_text_of_a_note_with_no_warrant(fields: dict[str, str]) -> None:
    assert warrant.shown({"text": "plain note", **fields}) == "plain note"


@pytest.mark.feature("warrant-shown")
def test_seat_notes_print_a_canon_warrant_after_its_text_and_leave_every_other_line_as_it_was() -> None:
    notes = [
        _note("canon", "caps stay at four", 1, at=0, warrant=WORDS),
        _note("canon", "old canon", 2, at=0),
        _note("note", "own note", 3, at=20 * DAY),
        _note("canon", "legacy canon", 4, warrant=WORDS),
    ]

    learned = sources.seat_notes(notes, SEAT, 20 * DAY)

    assert learned.canon == (
        f"- canon: legacy canon (warrant: {WORDS})",
        "- canon, 20 days old, check before acting: old canon",
        f"- canon, 20 days old, check before acting: caps stay at four (warrant: {WORDS})",
    )
    assert learned.own == ("- note, 0 days old: own note",)


@pytest.mark.feature("warrant-shown")
def test_learned_lines_print_a_canon_warrant_after_its_text_and_leave_every_other_line_as_it_was() -> None:
    notes = [
        _note("note", "own note", 1, at=DAY),
        _note("canon", "caps stay at four", 2, at=DAY, warrant=WORDS),
        _note("canon", "old canon", 3, at=DAY),
    ]

    assert prompt.learned_lines(notes, DAY) == [
        "4. Learned notes, canon first:",
        f"- canon, 0 days old: caps stay at four (warrant: {WORDS})",
        "- canon, 0 days old: old canon",
        "- note, 0 days old: own note",
    ]


@pytest.mark.feature("warrant-shown")
@pytest.mark.parametrize(
    "note,row",
    [
        (
            _note("canon", "caps stay at four", 7, at=0, warrant=WORDS),
            f"{SEAT}\t7\tcanon\t15 days old, check before acting\tcaps stay at four\t{WORDS}",
        ),
        (_note("note", "own note", 8, at=15 * DAY), f"{SEAT}\t8\tnote\t0 days old\town note\t"),
        (_note("insight", "legacy", 9), f"{SEAT}\t9\tinsight\t\tlegacy\t"),
    ],
    ids=["aged canon with its warrant", "fresh note", "note with no time"],
)
def test_a_listing_row_holds_seat_number_maturity_age_text_and_warrant(note: dict[str, Any], row: str) -> None:
    assert learned_cli.row(note, 15 * DAY) == row


@pytest.mark.feature("warrant-shown")
def test_the_listing_prints_one_row_per_note_in_the_order_given_at_the_time_given(
    capsys: pytest.CaptureFixture[str],
) -> None:
    notes = [_note("note", "one", 1, at=0), _note("canon", "two", 2, at=15 * DAY, warrant=WORDS)]

    learned_cli.listing(notes, 15 * DAY)

    assert capsys.readouterr().out == (
        f"{SEAT}\t1\tnote\t15 days old, check before acting\tone\t\n{SEAT}\t2\tcanon\t0 days old\ttwo\t{WORDS}\n"
    )


@pytest.mark.feature("warrant-shown")
def test_the_learned_command_lists_every_note_with_its_age_now_and_its_warrant(
    env: tuple[Any, Any, Any],  # noqa: F811
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    swarm, ledger, _ = env
    run("sw", "create", "--repo", "/repo")
    run("sw", "start")
    seat_agent(swarm, ledger, SLUG, "t1")
    monkeypatch.setattr(cli, "now_ms", lambda: 30 * DAY)
    swarm.memory.learn("eng-1@sw", "engineer", "old note because it held", 10 * DAY, "note")
    assert run("sw", "--as", MASTER, "learned", LAW, "--maturity", "canon", "--warrant", WORDS) == 0
    capsys.readouterr()

    assert run("sw", "learned", "--all") == 0

    assert capsys.readouterr().out.splitlines() == [
        "eng-1@sw\t1\tnote\t20 days old, check before acting\told note because it held\t",
        f"master@sw\t1\tcanon\t0 days old\t{LAW}\t{WORDS}",
    ]


@pytest.mark.feature("warrant-shown")
@pytest.mark.parametrize("mark", ["\t", "\r", "\n"], ids=["tab", "carriage return", "line feed"])
def test_the_learned_command_refuses_a_note_that_is_not_one_line(
    env: tuple[Any, Any, Any],  # noqa: F811
    capsys: pytest.CaptureFixture[str],
    mark: str,
) -> None:
    swarm, ledger, _ = env
    run("sw", "create", "--repo", "/repo")
    run("sw", "start")
    seat_agent(swarm, ledger, SLUG, "t1")
    capsys.readouterr()

    assert run("sw", "--as", ENGINEER, "learned", f"caps stay{mark}at four because the operator said so") == 1

    assert capsys.readouterr().err == f"swarm: {learned_cli.ONE_LINE}\n"
    assert swarm.memory.learned("eng-1@sw") == []


@pytest.mark.feature("warrant-shown")
@pytest.mark.parametrize("words", ALLOWED, ids=["note alone", "with its maturity", "with its maturity and warrant"])
def test_the_hard_gate_lets_a_note_through_alone_with_its_maturity_or_with_its_warrant(words: list[str]) -> None:
    assert context_recycle.learned_step(words) is True


@pytest.mark.feature("warrant-shown")
@pytest.mark.parametrize("words", REFUSED)
def test_the_hard_gate_refuses_every_other_learned_form(words: list[str]) -> None:
    assert context_recycle.learned_step(words) is False
