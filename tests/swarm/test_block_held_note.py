"""A block whose push panic holds keeps its reason beside the note about the saved patch, and names a note the ledger
missed while it ends well. The comments go through the ledger's own rules, which amend an agent's last comment."""

from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any

import pytest

from scripts.swarm import cli
from scripts.swarm.ledger_client import LedgerClient, LedgerUnreachable
from scripts.swarm.store import AgentRecord, RedisStore
from scripts.swarm_ledger import ledger_comments, ledger_core, ledger_workspace
from tests.helpers.seat import seat
from tests.swarm import test_close_silent_store as close
from tests.swarm.test_block_push import AGENT, HELD_NOTE, _panic, _task_commit, worktree
from tests.swarm.test_cli import env

_fixture = env, seat, worktree
HELD = HELD_NOTE.format(count=1)
REASON = "waiting on a token only the operator can create"
LONGEST = " ".join(["wait"] * ledger_comments.LIMITS["comment"])
UNSAID = "does not say why it is blocked"
UNPATCHED = "the note about the saved patch"


class Book(LedgerClient):
    """The ledger client over one task thread, which takes each comment by the ledger's own checks and amend rule. It
    does not answer a write of a text in ``missed``."""

    def __init__(self, rows: Any) -> None:
        super().__init__()
        self.rows = rows
        self.thread: list[dict[str, Any]] = []
        self.missed: set[str] = set()
        self.saves = True

    def task(self, slug: str, task_id: str) -> Any:
        return self.rows.task(slug, task_id)

    def update_task(
        self,
        slug: str,
        task_id: str,
        fields: dict[str, Any],
        by: str = "swarm",
        if_state: Iterable[str] = (),
        if_match: Mapping[str, object] | None = None,
    ) -> dict[str, Any]:
        if not self.saves:
            raise LedgerUnreachable("no answer")
        row: dict[str, Any] = self.rows.update_task(slug, task_id, fields, by, if_state, if_match)
        return row

    def _resource(self, slug: str, path: str, collection: bool = False) -> Any:
        assert (path, collection) == ("tasks/t1/comments", True)
        return [dict(entry) for entry in self.thread]

    def _call(self, slug: str, ops: list[dict[str, Any]] | None = None) -> dict[str, Any]:
        for op in ops or []:
            if op["text"] in self.missed:
                raise LedgerUnreachable("no answer")
            ledger_core.check_op(op)
            context = ledger_core.Context({"rev": 1, "stamps": {}, "members": {}}, 1, slug)
            assert ledger_comments.agent_thread_op(self.thread, op, context, "tasks/t1", "comment")
        return {}

    def said(self) -> list[str]:
        assert {entry["by"] for entry in self.thread} <= {AGENT}
        return [entry["text"] for entry in self.thread]


@pytest.fixture
def book(
    env: tuple[RedisStore, Any, Any],  # noqa: F811
    seat: Callable[..., AgentRecord],  # noqa: F811
    worktree: tuple[Any, Path, Path, Path],  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> Book:
    """The ledger of an agent on t1 whose one commit is not pushed while panic holds the push."""
    found = Book(worktree[0])
    monkeypatch.setattr(cli, "LedgerClient", lambda: found)
    _panic(env, monkeypatch)
    _task_commit(worktree[3])
    close.no_time(monkeypatch)
    capsys.readouterr()
    return found


def block(reason: str = REASON) -> int:
    return cli.main(["sw", "--as", AGENT, "block", reason])


def patch_file() -> Path:
    return ledger_workspace.folder("sw", "t1") / "repo.patch"


@pytest.mark.feature("panic-block-keeps-reason")
@pytest.mark.parametrize("reason", [REASON, LONGEST])
def test_a_block_under_panic_keeps_its_reason_as_the_newest_comment(
    book: Book, capsys: pytest.CaptureFixture[str], reason: str
) -> None:
    assert block(reason) == 0
    answer = close.said(capsys)
    assert "left" not in answer
    assert [held["patch"] for held in answer["held_patch"]] == [str(patch_file())]
    assert book.said() == [HELD, reason]


@pytest.mark.feature("panic-block-keeps-reason")
def test_a_block_under_panic_run_again_posts_neither_note_twice(book: Book) -> None:
    assert block() == 0
    assert block() == 0
    assert book.said() == [HELD, REASON]


@pytest.mark.feature("panic-block-keeps-reason")
@pytest.mark.parametrize(
    "missed, named, kept",
    [({HELD}, [UNPATCHED], [REASON]), ({REASON}, [UNSAID], [HELD]), ({HELD, REASON}, [UNPATCHED, UNSAID], [])],
)
def test_a_note_the_ledger_missed_is_named_and_the_block_ends_well(
    book: Book, capsys: pytest.CaptureFixture[str], missed: set[str], named: list[str], kept: list[str]
) -> None:
    book.missed = missed
    assert block() == 0
    answer = close.said(capsys)
    assert [text for text in (UNPATCHED, UNSAID) if text in answer["left"]] == named
    assert "message server" not in answer["left"]
    assert (answer["state"], book.rows.rows["t1"]["state"]) == ("blocked", "blocked")
    assert [held["patch"] for held in answer["held_patch"]] == [str(patch_file())]
    assert book.said() == kept
    book.missed = set()
    assert block() == 0
    assert "left" not in close.said(capsys)
    assert HELD in book.said() and book.said()[-1] == REASON


@pytest.mark.feature("panic-block-keeps-reason")
def test_a_block_under_panic_whose_task_was_not_saved_is_an_error(
    book: Book, capsys: pytest.CaptureFixture[str]
) -> None:
    book.saves = False
    assert block() == 1
    shown = capsys.readouterr()
    assert shown.out == "" and "no answer" in shown.err
    assert book.said() == []
    assert patch_file().is_file()
