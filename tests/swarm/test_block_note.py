"""A block that is run again posts its note once, and a note the ledger did not take is named while the block ends well."""

from typing import Any

import pytest

from scripts.swarm.ledger_client import LedgerRefused, LedgerUnreachable
from tests.helpers.seat import SLUG
from tests.swarm import test_close_silent_store as close
from tests.swarm.test_block_silent_store import AGENT, DONE, NOTE, held, naps, states
from tests.swarm.test_cli import env, run

_fixture = env, held, naps
OTHER = "needs a login"
UNSAID = "does not say why it is blocked"


def notes(held: Any) -> list[str]:  # noqa: F811
    """The comments the agent left on its task."""
    return [text for task, text, by in held.rows.comments if (task, by) == ("t1", AGENT)]


def answered(held: Any) -> None:  # noqa: F811
    """A peer comments on the task, after which the ledger adds a repeated comment of the agent as a new one."""
    held.rows.comments.append(("t1", "I take a look", held.peer))


def fail(monkeypatch: pytest.MonkeyPatch, held: Any, error: Exception, times: int | None, lands: bool = False) -> None:  # noqa: F811
    """Let the write of a comment raise ``error`` its first ``times`` tries, after the comment is saved if it
    ``lands``; every try when ``times`` is None."""
    works, tries = held.rows.comment, []

    def comment(*args: Any, **kwargs: Any) -> None:
        tries.append(args)
        missed = times is None or len(tries) <= times
        if lands or not missed:
            works(*args, **kwargs)
        if missed:
            raise error

    monkeypatch.setattr(held.rows, "comment", comment)


@pytest.mark.feature("block-note-posted-once")
def test_a_block_run_again_after_a_comment_of_a_peer_posts_its_note_once(held: Any) -> None:  # noqa: F811
    assert run(SLUG, "block", NOTE) == 0
    answered(held)
    assert run(SLUG, "block", NOTE) == 0
    assert notes(held) == [NOTE]
    assert states(held) == DONE


@pytest.mark.feature("block-note-posted-once")
def test_a_note_that_differs_from_the_last_one_of_the_agent_is_posted(held: Any) -> None:  # noqa: F811
    for note in (NOTE, OTHER, NOTE):
        assert run(SLUG, "block", note) == 0
        answered(held)
    assert notes(held) == [NOTE, OTHER, NOTE]


@pytest.mark.feature("block-note-posted-once")
@pytest.mark.parametrize("lands", [False, True])
def test_a_note_the_ledger_missed_once_is_on_the_task_once_and_nothing_is_left(
    held: Any,  # noqa: F811
    naps: list[float],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    lands: bool,
) -> None:
    fail(monkeypatch, held, LedgerUnreachable("no answer"), 1, lands)
    capsys.readouterr()
    assert run(SLUG, "block", NOTE) == 0
    assert "left" not in close.said(capsys)
    assert notes(held) == [NOTE]
    assert len(naps) == 1
    assert states(held) == DONE


@pytest.mark.feature("block-note-posted-once")
def test_a_note_the_ledger_never_took_is_named_and_the_next_block_posts_it(
    held: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    with monkeypatch.context() as silent:
        fail(silent, held, LedgerUnreachable("no answer"), None)
        close.no_time(silent)
        capsys.readouterr()
        assert run(SLUG, "block", NOTE) == 0
    answer = close.said(capsys)
    assert UNSAID in answer["left"] and "message server" not in answer["left"]
    assert (answer["state"], notes(held), states(held)) == ("blocked", [], DONE)
    assert run(SLUG, "block", NOTE) == 0
    assert "left" not in close.said(capsys)
    assert notes(held) == [NOTE]


@pytest.mark.feature("block-note-posted-once")
def test_a_note_the_ledger_refuses_is_an_error_and_the_agent_keeps_its_seat(
    held: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    fail(monkeypatch, held, LedgerRefused("comment refused, write plain words"), 1)
    capsys.readouterr()
    assert run(SLUG, "block", NOTE) == 1
    shown = capsys.readouterr()
    assert shown.out == "" and "write plain words" in shown.err
    assert states(held)[:3] == ("blocked", "working", AGENT)
    assert run(SLUG, "block", OTHER) == 0
    assert notes(held) == [OTHER]
