"""The shown warrant: a canon note's warrant after its text from scripts.inbox.warrant in scripts.seat_brief.sources
and scripts.swarm.prompt, the six column listing of scripts.swarm.learned_cli and the learned forms that
hooks.context.context_recycle lets past the hard gate."""

import argparse
import ast
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from hooks.context import context_recycle
from scripts.inbox import note_age, warrant
from scripts.seat_brief import sources
from scripts.swarm import cli, learned_cli, prompt
from scripts.swarm.store import SwarmError
from tests.helpers.seat import SLUG, seat_agent
from tests.swarm.hold_discovery import tracked
from tests.swarm.test_cli import env, run  # noqa: F401

pytestmark = pytest.mark.unit

SEAT = "eng-1@sw"
DAY = note_age.DAY_MS
WORDS = 'the operator typed: "caps stay at four"'
LAW = "caps stay at four because the operator said so"
MASTER, ENGINEER = "master@a1b2c3-0001", "engineer@a1b2c3-0001"
ALLOWED = [
    [LAW],
    [LAW, "--maturity", "insight"],
    [LAW, "--maturity", "canon", "--warrant", WORDS],
    [LAW, "--warrant", WORDS, "--maturity", "canon"],
]
REFUSED = [
    [],
    [LAW, "--maturity"],
    [LAW, "--warrant", WORDS],
    [LAW, "--maturity", "canon"],
    [LAW, "--maturity", "canon", "--warrant"],
    [LAW, "--maturity", "note", "--warrant", WORDS],
    [LAW, "--maturity", "insight", "--warrant", WORDS],
    [LAW, "--warrant", WORDS, "--maturity", "insight"],
    [LAW, "--maturity", "canon", "--maturity", "canon"],
    [LAW, "--warrant", WORDS, "--warrant", WORDS],
    [LAW, "--maturity", "canon", "--reason", "kept"],
    [LAW, "--maturity", "canon", "--warrant", WORDS, "--all"],
    [LAW, "--maturity", "canon", "--warrant", WORDS, "--maturity", "canon"],
]
BREAKS = ["\t", "\n", "\r", "\x0b", "\x0c", "\x1c", "\x1d", "\x1e", "\x85", "\u2028", "\u2029"]
BREAK_IDS = [f"U+{ord(mark):04X}" for mark in BREAKS]
ROOT = Path(__file__).resolve().parents[2]
READERS = {"age", "label"}
PRINTERS = {"held", "shown"}
LABEL_CHECK = "scripts/feature_checks/seat_note_age.py::lines"


def _note(maturity: str, text: str, number: int, **fields: Any) -> dict[str, Any]:
    return {"maturity": maturity, "text": text, "number": number, "seat": SEAT, **fields}


def _is_call(node: ast.AST, module: str, names: set[str]) -> bool:
    return (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == module
        and node.func.attr in names
    )


def _renamed(node: ast.AST) -> bool:
    if isinstance(node, ast.ImportFrom):
        other = any(alias.name == "note_age" and alias.asname not in (None, "note_age") for alias in node.names)
        return other or (node.module or "").endswith("note_age")
    return isinstance(node, ast.Import) and any(alias.name.endswith("note_age") for alias in node.names)


def _age_readers(source: str) -> dict[str, bool]:
    """Each function name of the source that reads a note's age, with whether every function of that name also
    takes the note's warrant. A read outside every function is the unit `module` and a note age module imported
    under another name is the unit `import`: neither can take the warrant."""
    tree = ast.parse(source)
    functions = [node for node in ast.walk(tree) if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)]
    inside = {id(node) for function in functions for node in ast.walk(function)}
    readers: dict[str, bool] = {}
    for function in functions:
        if any(_is_call(node, "note_age", READERS) for node in ast.walk(function)):
            takes = any(_is_call(node, "warrant", PRINTERS) for node in ast.walk(function))
            readers[function.name] = readers.get(function.name, True) and takes
    loose = any(_is_call(node, "note_age", READERS) and id(node) not in inside for node in ast.walk(tree))
    renamed = any(_renamed(node) for node in ast.walk(tree))
    return readers | ({"module": False} if loose else {}) | ({"import": False} if renamed else {})


def _readers_under(*roots: str, read: Callable[[str], dict[str, bool]] = _age_readers) -> dict[str, bool]:
    """Each reader of a note's age in the Python sources under the roots, by path and function name. A source
    that never names the note age module holds no reader, so only the sources that name it are handed on."""
    top = tracked(ROOT, ROOT)
    return {
        f"{path.relative_to(top).as_posix()}::{name}": takes
        for root in roots
        for path in sorted((top / root).rglob("*.py"))
        for source in [path.read_text()]
        if "note_age" in source
        for name, takes in read(source).items()
    }


@pytest.mark.feature("warrant-shown")
def test_shown_prints_the_warrant_after_the_text() -> None:
    law = {"maturity": "canon", "text": "caps stay at four", "warrant": WORDS}

    assert warrant.shown(law) == f"caps stay at four (warrant: {WORDS})"
    assert warrant.held(law) == WORDS


@pytest.mark.feature("warrant-shown")
@pytest.mark.parametrize("fields", [{}, {"warrant": ""}], ids=["no warrant", "empty warrant"])
def test_shown_is_the_bare_text_of_a_note_with_no_warrant(fields: dict[str, str]) -> None:
    assert warrant.shown({"maturity": "canon", "text": "plain note", **fields}) == "plain note"
    assert warrant.held({"maturity": "canon", "text": "plain note", **fields}) == ""


@pytest.mark.feature("warrant-shown")
@pytest.mark.parametrize(
    "fields",
    [{"maturity": "data"}, {"maturity": "note"}, {"maturity": "insight"}, {}],
    ids=["data", "note", "insight", "no maturity"],
)
def test_a_note_that_is_not_canon_shows_no_warrant(fields: dict[str, str]) -> None:
    lowered = {"text": "plain note", "warrant": WORDS, **fields}

    assert warrant.shown(lowered) == "plain note"
    assert warrant.held(lowered) == ""


@pytest.mark.feature("warrant-shown")
def test_every_reader_of_a_note_age_under_scripts_and_hooks_takes_the_warrant_too() -> None:
    readers = _readers_under("scripts", "hooks")

    assert {name for name, takes in readers.items() if not takes} == {LABEL_CHECK}
    assert {name for name, takes in readers.items() if takes} >= {
        "scripts/seat_brief/sources.py::seat_notes",
        "scripts/swarm/prompt.py::learned_lines",
        "scripts/swarm/learned_cli.py::row",
    }


@pytest.mark.feature("warrant-shown")
def test_the_scan_hands_on_only_the_sources_that_name_the_note_age_module() -> None:
    handed: list[str] = []

    def counted(source: str) -> dict[str, bool]:
        handed.append(source)
        return _age_readers(source)

    assert _readers_under("scripts", "hooks", read=counted) == _readers_under("scripts", "hooks")
    assert handed and all("note_age" in source for source in handed)


@pytest.mark.feature("warrant-shown")
@pytest.mark.parametrize(
    "source",
    [
        "def line(note, now):\n    return ages.label(note, now)\n",
        "from scripts.inbox import warrant as ages\n",
        "import scripts.inbox.warrant\n",
    ],
    ids=["a call through another name", "another module renamed", "another dotted module"],
)
def test_a_source_that_never_names_the_note_age_module_holds_no_reader(source: str) -> None:
    assert _age_readers(source) == {}


@pytest.mark.feature("warrant-shown")
def test_a_reader_of_a_note_age_that_prints_the_bare_text_is_found() -> None:
    source = (
        "def bare(note, now):\n    return f'- {note_age.label(note, now)}: {note[\"text\"]}'\n"
        "async def aged(note, now):\n    return note_age.age(note, now)\n"
        "def whole(note, now):\n    return note_age.label(note, now) + warrant.shown(note)\n"
        "def column(note, now):\n    return note_age.age(note, now) + warrant.held(note)\n"
        "def other(note, now):\n    return note_age.now_ms() + other.label(note) + warrant.clean(label(note))\n"
    )
    whole = "def line(note, now):\n    return note_age.label(note, now) + warrant.shown(note)\n"
    bare = "def line(note, now):\n    return note_age.label(note, now)\n"

    assert _age_readers(source) == {"bare": False, "aged": False, "whole": True, "column": True}
    assert _age_readers(source + "LINE = note_age.label(NOTE, 0)\n")["module"] is False
    assert _age_readers(whole + bare) == {"line": False}
    assert _age_readers(bare + whole) == {"line": False}
    assert _age_readers(whole + whole) == {"line": True}


@pytest.mark.feature("warrant-shown")
@pytest.mark.parametrize(
    "line,found",
    [
        ("from scripts.inbox.note_age import label", {"import": False}),
        ("from scripts.inbox import note_age as ages", {"import": False}),
        ("import scripts.inbox.note_age", {"import": False}),
        ("from scripts.inbox import note_age, warrant", {}),
        ("from scripts.inbox import note_age as note_age", {}),
    ],
    ids=["a name of the module", "the module renamed", "the dotted module", "the module", "the module as itself"],
)
def test_a_note_age_module_imported_under_another_name_is_found(line: str, found: dict[str, bool]) -> None:
    assert _age_readers(line + "\n") == found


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
        (_note("canon", "old canon", 10, at=15 * DAY), f"{SEAT}\t10\tcanon\t0 days old\told canon\t"),
        (
            _note("insight", "lowered", 11, at=15 * DAY, warrant=WORDS),
            f"{SEAT}\t11\tinsight\t0 days old\tlowered\t",
        ),
    ],
    ids=[
        "aged canon with its warrant",
        "fresh note",
        "note with no time",
        "canon with no warrant",
        "warrant on a note that is not canon",
    ],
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
def test_the_listing_leaves_out_and_names_every_note_that_is_not_one_line_of_six_columns(
    capsys: pytest.CaptureFixture[str],
) -> None:
    notes = [
        _note("note", "one", 1, at=0),
        _note("note", "two\tcolumns", 2, at=0),
        _note("canon", "three", 3, at=0, warrant=WORDS),
        _note("insight", "four\nlines", 4, at=0),
        _note("canon", "five", 5, at=0, warrant="a\tb"),
        {**_note("note", "six", 6, at=0), "seat": "ci-1@sw"},
        {**_note("note", "seven\r", 7, at=0), "seat": "ci-1@sw"},
    ]

    with pytest.raises(SwarmError) as refused:
        learned_cli.listing(notes, 0)

    assert str(refused.value) == learned_cli.UNLISTED.format(notes="eng-1@sw 2, eng-1@sw 4, eng-1@sw 5, ci-1@sw 7")
    assert str(refused.value) == (
        "learned notes left out of the listing, each holds a tab or a line break: "
        "eng-1@sw 2, eng-1@sw 4, eng-1@sw 5, ci-1@sw 7; retire each one"
    )
    assert capsys.readouterr().out == (
        f"{SEAT}\t1\tnote\t0 days old\tone\t\n"
        f"{SEAT}\t3\tcanon\t0 days old\tthree\t{WORDS}\n"
        "ci-1@sw\t6\tnote\t0 days old\tsix\t\n"
    )


@pytest.mark.feature("warrant-shown")
@pytest.mark.parametrize("mark", BREAKS, ids=BREAK_IDS)
@pytest.mark.parametrize("text", ["caps stay{mark}at four", "caps stay at four{mark}"], ids=["inside", "at the end"])
def test_the_listing_leaves_out_a_stored_note_with_any_break_in_its_text(
    capsys: pytest.CaptureFixture[str], mark: str, text: str
) -> None:
    with pytest.raises(SwarmError, match="eng-1@sw 8; retire each one"):
        learned_cli.listing([_note("note", text.format(mark=mark), 8, at=0)], 0)

    assert capsys.readouterr().out == ""


@pytest.mark.feature("warrant-shown")
def test_the_learned_command_names_a_stored_note_that_is_not_one_line_until_it_is_retired(
    env: tuple[Any, Any, Any],  # noqa: F811
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    swarm, ledger, _ = env
    run("sw", "create", "--repo", "/repo")
    run("sw", "start")
    seat_agent(swarm, ledger, SLUG, "t1")
    monkeypatch.setattr(cli, "now_ms", lambda: DAY)
    swarm.memory.learn("eng-1@sw", "engineer", "first line\nsecond line", DAY, "note")
    swarm.memory.learn("eng-1@sw", "engineer", "whole note because it held", DAY, "note")
    capsys.readouterr()

    assert run("sw", "learned", "--all") == 1

    listed = capsys.readouterr()
    assert listed.out == "eng-1@sw\t2\tnote\t0 days old\twhole note because it held\t\n"
    assert listed.err == f"swarm: {learned_cli.UNLISTED.format(notes='eng-1@sw 1')}\n"

    assert run("sw", "retire", "eng-1@sw", "1", "--reason", "not one line") == 0
    capsys.readouterr()
    assert run("sw", "learned", "--all") == 0

    listed = capsys.readouterr()
    assert listed.out == "eng-1@sw\t2\tnote\t0 days old\twhole note because it held\t\n"
    assert listed.err == ""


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


class _Untouched:
    """A store whose seat memory fails the test when a refused note reaches it."""

    @property
    def memory(self) -> Any:
        raise AssertionError("a refused note reached the seat memory")


@pytest.mark.feature("warrant-shown")
@pytest.mark.parametrize("mark", BREAKS, ids=BREAK_IDS)
@pytest.mark.parametrize("text", ["caps stay{mark}at four", "caps stay at four{mark}"], ids=["inside", "at the end"])
def test_learn_refuses_every_tab_and_line_break_before_any_write(mark: str, text: str) -> None:
    args = argparse.Namespace(text=text.format(mark=mark), maturity="note")
    store: Any = _Untouched()

    with pytest.raises(SwarmError) as refused:
        learned_cli.learn(store, SEAT, "engineer", args, 0)

    assert str(refused.value) == learned_cli.ONE_LINE


@pytest.mark.feature("warrant-shown")
@pytest.mark.parametrize(
    "words",
    ALLOWED,
    ids=["note alone", "with its maturity", "canon with its warrant", "canon with its warrant first"],
)
def test_the_hard_gate_lets_a_note_through_alone_with_its_maturity_or_with_its_warrant(words: list[str]) -> None:
    assert context_recycle.learned_step(words) is True


@pytest.mark.feature("warrant-shown")
@pytest.mark.parametrize("words", REFUSED)
def test_the_hard_gate_refuses_every_other_learned_form(words: list[str]) -> None:
    assert context_recycle.learned_step(words) is False
