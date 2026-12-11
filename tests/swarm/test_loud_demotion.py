"""Loud demotion through scripts.swarm.cli: demote and retire with who, why and a lost warrant, the retired
listing and its row builder, and the master prompt that names them."""

import json
from typing import Any

import pytest

from hooks.mcp import culture as mcp_culture
from scripts.seat_brief import sources as seat_brief_sources
from scripts.swarm import cli, learned_cli, prompt
from scripts.swarm.store import SwarmError
from tests.helpers.seat import SLUG, seat_agent
from tests.swarm.test_cli import env, run  # noqa: F401

pytestmark = pytest.mark.unit

MASTER, ENGINEER, CI = "master@a1b2c3-0001", "engineer@a1b2c3-0001", "ci@a1b2c3-0001"
WORDS = 'the operator typed: "caps stay at four"'


def _seated(seated: tuple[Any, Any, Any]) -> Any:
    swarm, ledger, _ = seated
    run("sw", "create", "--repo", "/repo")
    run("sw", "start")
    seat_agent(swarm, ledger, SLUG, "t1")
    seat_agent(swarm, ledger, SLUG, "t2")
    return swarm


def _retired_note(
    seat: str, number: int, maturity: str, by: str, reason: str, text: str, successor: int | None = None
) -> dict[str, Any]:
    retired: dict[str, Any] = {"by": by, "reason": reason}
    if successor is not None:
        retired["successor"] = successor
    return {"seat": seat, "number": number, "maturity": maturity, "text": text, "retired": retired}


@pytest.mark.feature("loud-demotion")
def test_the_master_demotes_a_canon_note_and_prints_the_warrant_it_lost(
    env: tuple[Any, Any, Any],  # noqa: F811
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    swarm = _seated(env)
    run("sw", "--as", ENGINEER, "learned", "lesson one because it held")
    run("sw", "--as", MASTER, "promote", "eng-1", "1", "canon", "--reason", "always held", "--warrant", WORDS)
    monkeypatch.setattr(cli, "now_ms", lambda: 9_000)
    capsys.readouterr()

    assert run("sw", "--as", MASTER, "demote", "eng-1", "1", "insight", "--reason", "one incident") == 0

    assert json.loads(capsys.readouterr().out) == {
        "seat": "eng-1@sw",
        "number": 1,
        "from": "canon",
        "to": "insight",
        "by": MASTER,
        "reason": "one incident",
        "at": 9_000,
        "warrant": WORDS,
    }
    note = swarm.memory.learned("eng-1@sw")[0]
    assert note["maturity"] == "insight"
    assert "warrant" not in note
    assert note["demotions"] == [
        {"from": "canon", "to": "insight", "by": MASTER, "reason": "one incident", "at": 9_000, "warrant": WORDS}
    ]


@pytest.mark.feature("loud-demotion")
def test_a_demotion_of_a_note_with_no_warrant_prints_and_stores_none(
    env: tuple[Any, Any, Any],  # noqa: F811
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    swarm = _seated(env)
    run("sw", "--as", ENGINEER, "learned", "lesson one because it held", "--maturity", "insight")
    monkeypatch.setattr(cli, "now_ms", lambda: 3_000)
    capsys.readouterr()

    assert run("sw", "--as", MASTER, "demote", "eng-1", "1", "note", "--reason", "one incident") == 0

    assert json.loads(capsys.readouterr().out) == {
        "seat": "eng-1@sw",
        "number": 1,
        "from": "insight",
        "to": "note",
        "by": MASTER,
        "reason": "one incident",
        "at": 3_000,
    }
    assert "warrant" not in swarm.memory.learned("eng-1@sw")[0]


@pytest.mark.feature("loud-demotion")
@pytest.mark.parametrize(
    ("seat", "number", "maturity", "reason", "refusal"),
    [
        ("eng-1", 1, "insight", "same level", "learned note 1 is insight; demote only lowers it"),
        ("eng-1", 1, "canon", "higher", "learned note 1 is insight; demote only lowers it"),
        ("eng-1", 9, "data", "no such note", "seat eng-1@sw has no learned note 9"),
        ("eng-1", 1, "data", " ", "a demotion needs a reason"),
        ("eng-1@other", 1, "data", "x", "eng-1@other is not a seat of swarm sw"),
    ],
    ids=["same level", "higher target", "missing note", "blank reason", "other swarm"],
)
def test_the_demote_command_refuses_anything_but_a_lowering_with_a_reason(
    env: tuple[Any, Any, Any],  # noqa: F811
    capsys: pytest.CaptureFixture[str],
    seat: str,
    number: int,
    maturity: str,
    reason: str,
    refusal: str,
) -> None:
    swarm = _seated(env)
    run("sw", "--as", ENGINEER, "learned", "lesson one because it held", "--maturity", "insight")
    before = swarm.memory.learned("eng-1@sw")
    capsys.readouterr()

    assert run("sw", "--as", MASTER, "demote", seat, str(number), maturity, "--reason", reason) == 1

    out = capsys.readouterr()
    assert out.err == f"swarm: {refusal}\n"
    assert out.out == ""
    assert swarm.memory.learned("eng-1@sw") == before


@pytest.mark.feature("loud-demotion")
def test_the_demote_command_refuses_an_already_retired_note(
    env: tuple[Any, Any, Any],  # noqa: F811
    capsys: pytest.CaptureFixture[str],
) -> None:
    swarm = _seated(env)
    run("sw", "--as", ENGINEER, "learned", "lesson one because it held")
    run("sw", "--as", MASTER, "retire", "eng-1", "1", "--reason", "stale")
    before = swarm.memory.learned("eng-1@sw")
    capsys.readouterr()

    assert run("sw", "--as", MASTER, "demote", "eng-1", "1", "data", "--reason", "x") == 1

    out = capsys.readouterr()
    assert out.err == "swarm: learned note 1 is retired; a retired note is not demoted\n"
    assert out.out == ""
    assert swarm.memory.learned("eng-1@sw") == before


@pytest.mark.feature("loud-demotion")
def test_retire_with_a_successor_prints_and_stores_it(
    env: tuple[Any, Any, Any],  # noqa: F811
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    swarm = _seated(env)
    run("sw", "--as", ENGINEER, "learned", "first because it held")
    run("sw", "--as", ENGINEER, "learned", "second because it held")
    monkeypatch.setattr(cli, "now_ms", lambda: 5_000)
    capsys.readouterr()

    assert run("sw", "--as", MASTER, "retire", "eng-1", "1", "--reason", "replaced", "--successor", "2") == 0

    assert json.loads(capsys.readouterr().out) == {"seat": "eng-1@sw", "number": 1, "retired": True, "successor": 2}
    assert swarm.memory.learned("eng-1@sw")[0]["retired"] == {
        "by": MASTER,
        "reason": "replaced",
        "at": 5_000,
        "successor": 2,
    }


@pytest.mark.feature("loud-demotion")
def test_a_plain_retire_prints_and_stores_exactly_three_fields(
    env: tuple[Any, Any, Any],  # noqa: F811
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    swarm = _seated(env)
    run("sw", "--as", ENGINEER, "learned", "first because it held")
    monkeypatch.setattr(cli, "now_ms", lambda: 5_000)
    capsys.readouterr()

    assert run("sw", "--as", MASTER, "retire", "eng-1", "1", "--reason", "stale") == 0

    assert json.loads(capsys.readouterr().out) == {"seat": "eng-1@sw", "number": 1, "retired": True}
    assert swarm.memory.learned("eng-1@sw")[0]["retired"] == {"by": MASTER, "reason": "stale", "at": 5_000}


@pytest.mark.feature("loud-demotion")
@pytest.mark.parametrize(
    ("seat", "number", "reason", "successor", "refusal"),
    [
        ("eng-1", 1, " ", None, "a retirement needs a reason"),
        ("eng-1", 1, "x", 1, "learned note 1 cannot be its own successor"),
        ("eng-1", 1, "x", 9, "seat eng-1@sw has no learned note 9 to succeed note 1"),
        ("eng-1@other", 1, "x", None, "eng-1@other is not a seat of swarm sw"),
    ],
    ids=["blank reason", "own successor", "missing successor", "other swarm"],
)
def test_the_retire_command_refuses_anything_but_a_reason_and_a_live_successor(
    env: tuple[Any, Any, Any],  # noqa: F811
    capsys: pytest.CaptureFixture[str],
    seat: str,
    number: int,
    reason: str,
    successor: int | None,
    refusal: str,
) -> None:
    swarm = _seated(env)
    run("sw", "--as", ENGINEER, "learned", "first because it held")
    before = swarm.memory.learned("eng-1@sw")
    capsys.readouterr()

    args = ["sw", "--as", MASTER, "retire", seat, str(number), "--reason", reason]
    if successor is not None:
        args += ["--successor", str(successor)]

    assert run(*args) == 1

    out = capsys.readouterr()
    assert out.err == f"swarm: {refusal}\n"
    assert out.out == ""
    assert swarm.memory.learned("eng-1@sw") == before


@pytest.mark.feature("loud-demotion")
def test_the_retire_command_refuses_an_already_retired_note(
    env: tuple[Any, Any, Any],  # noqa: F811
    capsys: pytest.CaptureFixture[str],
) -> None:
    swarm = _seated(env)
    run("sw", "--as", ENGINEER, "learned", "first because it held")
    run("sw", "--as", MASTER, "retire", "eng-1", "1", "--reason", "stale")
    before = swarm.memory.learned("eng-1@sw")
    capsys.readouterr()

    assert run("sw", "--as", MASTER, "retire", "eng-1", "1", "--reason", "again") == 1

    out = capsys.readouterr()
    assert out.err == "swarm: learned note 1 is already retired\n"
    assert out.out == ""
    assert swarm.memory.learned("eng-1@sw") == before


@pytest.mark.feature("loud-demotion")
def test_the_retire_command_refuses_a_retired_successor(
    env: tuple[Any, Any, Any],  # noqa: F811
    capsys: pytest.CaptureFixture[str],
) -> None:
    swarm = _seated(env)
    run("sw", "--as", ENGINEER, "learned", "first because it held")
    run("sw", "--as", ENGINEER, "learned", "second because it held")
    run("sw", "--as", MASTER, "retire", "eng-1", "2", "--reason", "stale")
    before = swarm.memory.learned("eng-1@sw")
    capsys.readouterr()

    assert run("sw", "--as", MASTER, "retire", "eng-1", "1", "--reason", "x", "--successor", "2") == 1

    out = capsys.readouterr()
    assert out.err == "swarm: learned note 2 is retired and cannot succeed note 1\n"
    assert out.out == ""
    assert swarm.memory.learned("eng-1@sw") == before


@pytest.mark.feature("loud-demotion")
def test_the_retired_listing_through_the_command_in_scope_and_with_all(
    env: tuple[Any, Any, Any],  # noqa: F811
    capsys: pytest.CaptureFixture[str],
) -> None:
    _seated(env)
    run("sw", "--as", ENGINEER, "learned", "eng one because it held")
    run("sw", "--as", ENGINEER, "learned", "eng two because it held")
    run("sw", "--as", CI, "learned", "ci one because it held")
    run("sw", "--as", MASTER, "retire", "eng-1", "1", "--reason", "replaced", "--successor", "2")
    run("sw", "--as", MASTER, "retire", "ci-1", "1", "--reason", "stale")
    capsys.readouterr()

    assert run("sw", "--as", ENGINEER, "learned", "--retired") == 0
    assert capsys.readouterr().out == f"eng-1@sw\t1\tnote\t{MASTER}\treplaced\t2\teng one because it held\n"

    capsys.readouterr()
    assert run("sw", "--as", ENGINEER, "learned", "--retired", "--all") == 0
    assert capsys.readouterr().out.splitlines() == [
        f"ci-1@sw\t1\tnote\t{MASTER}\tstale\t\tci one because it held",
        f"eng-1@sw\t1\tnote\t{MASTER}\treplaced\t2\teng one because it held",
    ]

    capsys.readouterr()
    assert run("sw", "--as", ENGINEER, "learned", "--all") == 0
    assert capsys.readouterr().out == "eng-1@sw\t2\tnote\t0 days old\teng two because it held\t\n"


@pytest.mark.feature("loud-demotion")
def test_retired_row_collapses_whitespace_and_leaves_the_successor_column_empty_without_one() -> None:
    named = _retired_note("eng-1@sw", 1, "note", "master@sw", "  kept   twice  ", "first", successor=3)
    plain = _retired_note("eng-1@sw", 2, "note", "master@sw", "stale", "second")

    assert learned_cli.retired_row(named) == "eng-1@sw\t1\tnote\tmaster@sw\tkept twice\t3\tfirst"
    assert learned_cli.retired_row(plain) == "eng-1@sw\t2\tnote\tmaster@sw\tstale\t\tsecond"


@pytest.mark.feature("loud-demotion")
def test_the_retired_listing_prints_rows_in_order_and_names_every_broken_one(
    capsys: pytest.CaptureFixture[str],
) -> None:
    notes = [
        _retired_note("eng-1@sw", 1, "note", "master@sw", "stale", "one"),
        _retired_note("eng-1@sw", 2, "note", "master@sw", "stale", "two\tcolumns"),
        _retired_note("eng-1@sw", 3, "note", "master@sw", "stale", "three\nlines"),
    ]

    with pytest.raises(SwarmError) as refused:
        learned_cli.listing(notes, 0, retired=True)

    assert capsys.readouterr().out == "eng-1@sw\t1\tnote\tmaster@sw\tstale\t\tone\n"
    assert str(refused.value) == learned_cli.UNLISTED_RETIRED.format(notes="eng-1@sw 2, eng-1@sw 3")


@pytest.mark.feature("loud-demotion")
def test_learned_with_text_or_prune_refuses_retired_before_any_write(
    env: tuple[Any, Any, Any],  # noqa: F811
    capsys: pytest.CaptureFixture[str],
) -> None:
    swarm = _seated(env)
    before = swarm.memory.learned("eng-1@sw")
    capsys.readouterr()

    assert run("sw", "--as", ENGINEER, "learned", "lesson because it held", "--retired") == 1
    assert capsys.readouterr().err == f"swarm: {learned_cli.RETIRED_LISTS}\n"
    assert swarm.memory.learned("eng-1@sw") == before

    assert run("sw", "--as", ENGINEER, "learned", "--prune", "--retired") == 1
    assert capsys.readouterr().err == f"swarm: {learned_cli.RETIRED_LISTS}\n"
    assert swarm.memory.learned("eng-1@sw") == before


@pytest.mark.feature("loud-demotion")
def test_a_demoted_note_leaves_other_seats_and_stays_on_its_own(
    env: tuple[Any, Any, Any],  # noqa: F811
    capsys: pytest.CaptureFixture[str],
) -> None:
    _seated(env)
    run("sw", "--as", ENGINEER, "learned", "shared law because it held")
    run("sw", "--as", MASTER, "promote", "eng-1", "1", "canon", "--reason", "always held", "--warrant", WORDS)
    capsys.readouterr()

    assert run("sw", "--as", CI, "learned") == 0
    assert "shared law because it held" in capsys.readouterr().out

    assert run("sw", "--as", MASTER, "demote", "eng-1", "1", "note", "--reason", "one incident") == 0
    capsys.readouterr()

    assert run("sw", "--as", CI, "learned") == 0
    assert "shared law because it held" not in capsys.readouterr().out

    assert run("sw", "--as", ENGINEER, "learned") == 0
    assert "shared law because it held" in capsys.readouterr().out


@pytest.mark.feature("loud-demotion")
def test_a_retired_note_is_left_out_of_the_seat_brief_and_the_mcp_seat_resource(
    env: tuple[Any, Any, Any],  # noqa: F811
) -> None:
    swarm = _seated(env)
    run("sw", "--as", ENGINEER, "learned", "live note because it held")
    run("sw", "--as", ENGINEER, "learned", "stale note because it held twice")
    run("sw", "--as", MASTER, "retire", "eng-1", "2", "--reason", "stale")

    brief = seat_brief_sources.RedisSeat(SLUG, ENGINEER, lambda: swarm).brief()

    assert brief is not None
    assert any("live note because it held" in line for line in brief.learned.own)
    assert all("stale note because it held twice" not in line for line in brief.learned.own)

    text = mcp_culture.seat_text(swarm, SLUG, "eng-1@sw")
    assert "live note because it held" in text
    assert "stale note because it held twice" not in text


@pytest.mark.feature("loud-demotion")
def test_the_master_prompt_names_demote_retire_and_the_retired_listing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(prompt, "summary_lines", lambda slug: [])
    text = prompt.build_master("probe", "/repo", "master", {})
    me = "agentihooks swarm probe --as master"
    assert (
        f"- Lower or retire a note that no longer holds, and say why: {me} demote <seat> <number> data|note|insight "
        f'--reason "<why>" lowers one and records the warrant it lost; {me} retire <seat> <number> --reason "<why>" '
        f"--successor <number> retires one and names the live note that replaces it; {me} learned --retired --all "
        "lists every retirement with who, why and successor. Check a note marked to check, older than 14 days, "
        "against live evidence before you act on it."
    ) in text


@pytest.mark.feature("loud-demotion")
def test_the_three_constants_keep_their_words() -> None:
    assert learned_cli.ONLY_MASTER_DEMOTE == "only the master or the operator demotes a learned note"
    assert learned_cli.RETIRED_LISTS == "learned --retired lists the retired notes: it takes no note and no --prune"
    assert learned_cli.UNLISTED_RETIRED == (
        "retired notes left out of the listing, each holds a tab or a line break: {notes}"
    )
