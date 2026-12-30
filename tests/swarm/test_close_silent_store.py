"""A close whose task is saved ends well when the message server misses an answer, and names what is left of it."""

import importlib
import json
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.inbox import exits
from scripts.inbox.store import InboxStore
from scripts.storage.errors import NotPermitted, StoreError, StoreGone, StoreSilent
from scripts.swarm import cli, doc_report, fresh_proof, waits
from scripts.swarm.store import RedisStore, SwarmError
from tests.helpers.seat import SLUG, seat_agent
from tests.swarm.test_cli import env, run
from tests.swarm.test_done_direct_fix import AGENT, COMMIT, WAITING, held, landed, prove, seat_state

_fixture = env, landed
RUNNER = "scripts.swarm.after_save"
NOTICES, SEAT, MAIL, REPORT = "its wait notices", "its claim and seat", "its open inbox items", "its doc item report"
STEPS = {
    NOTICES: (waits, "settle_notices"),
    SEAT: (RedisStore, "put_agent"),
    MAIL: (InboxStore, "withdraw"),
    REPORT: (InboxStore, "send"),
}
ERRORS = (StoreGone("cut"), StoreSilent("no answer"))
CLOSES = [*(("waiting", step) for step in (NOTICES, SEAT, MAIL)), *(("done", step) for step in STEPS)]
MISSED = [(close, (step, error)) for close, step in CLOSES for error in ERRORS]


@pytest.fixture(autouse=True)
def no_github(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    gh = tmp_path / "gh"
    gh.write_text('#!/usr/bin/env bash\nset -euo pipefail\nprintf called > "$0.called"\nexit 97\n')
    gh.chmod(0o755)
    monkeypatch.setenv("PATH", str(tmp_path), prepend=":")
    yield
    assert not (tmp_path / "gh.called").exists(), "close test invoked gh"


@pytest.mark.feature("close-survives-silent-store")
def test_the_commit_read_keeps_its_github_command(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[list[str], dict[str, Any]]] = []
    answer = {"files": [{"filename": "scripts/swarm/cli.py"}]}

    def command(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append((argv, kwargs))
        return subprocess.CompletedProcess(argv, 0, json.dumps(answer), "")

    monkeypatch.setattr(fresh_proof, "subprocess", SimpleNamespace(run=command))
    path = f"repos/o/r/commits/{'a' * 40}?per_page=100&page=1"
    assert fresh_proof._read(path) == answer
    assert calls == [(["gh", "api", path], {"capture_output": True, "text": True, "timeout": 20})]


def pauses(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """The pauses the steps after the save take, none of them waited for; every other sleep of the process is real."""
    taken: list[float] = []
    clock = SimpleNamespace(monotonic=time.monotonic, sleep=taken.append)
    monkeypatch.setattr(importlib.import_module(RUNNER), "time", clock)
    return taken


@pytest.fixture
def naps(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    return pauses(monkeypatch)


@pytest.mark.feature("close-survives-silent-store")
def test_the_wait_for_a_child_process_is_no_pause_of_the_command(naps: list[float]) -> None:
    subprocess.run([sys.executable, "-c", "import time; time.sleep(0.2)"], timeout=60, check=True)
    assert naps == []


@pytest.fixture
def mail(landed: Any, monkeypatch: pytest.MonkeyPatch) -> Any:  # noqa: F811
    """The inbox, an open item a peer sent the agent, and the notice of an ended wait on the agent's task."""

    def commit(path: str) -> dict[str, Any]:
        if path == f"repos/o/r/git/trees/{'a' * 40}?recursive=1":
            return {"tree": [], "truncated": False}
        assert path == f"repos/o/r/commits/{'a' * 40}?per_page=100&page=1"
        return {"files": [{"filename": "scripts/swarm/cli.py"}]}

    monkeypatch.setattr(fresh_proof, "_read", commit)
    store, rows, _ = landed
    peer = seat_agent(store, rows, SLUG, "t2").name
    [agent] = [found for found in store.agents(SLUG) if found.name == AGENT]
    inbox = InboxStore(store.redis)
    notice = inbox.send(waits.SENDER, agent.seat, "Your wait on task t2 has ended. Pick task t1 back up: go on")
    return SimpleNamespace(inbox=inbox, peer=peer, item=inbox.send(peer, AGENT, "contract confirmed"), notice=notice)


def missed(monkeypatch: pytest.MonkeyPatch, step: str, error: StoreError, times: int | None) -> list[str]:
    """Let ``step`` raise ``error`` its first ``times`` tries, every try when None; returns the list of its tries."""
    owner, name = STEPS[step]
    works: Callable[..., Any] = getattr(owner, name)
    tries: list[str] = []

    def call(*args: Any, **kwargs: Any) -> Any:
        tries.append(step)
        if times is None or len(tries) <= times:
            raise error
        return works(*args, **kwargs)

    monkeypatch.setattr(owner, name, call)
    return tries


def no_time(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(importlib.import_module(RUNNER), "RETRY_S", 0.0)


def ready_to_close(landed: Any, close: str) -> None:  # noqa: F811
    """Leave t1 the landing that waits for its fresh session check, or give it that check and a doc item to report."""
    store, rows, _ = landed
    if close == "done":
        prove(store)
        rows.rows["t1"][doc_report.ITEMS] = ["Item 4"]


def closed(rows: Any, close: str) -> bool:
    return bool(held(rows) == WAITING if close == "waiting" else rows.rows["t1"]["state"] == "done")


def said(capsys: pytest.CaptureFixture[str]) -> dict[str, Any]:
    [line] = capsys.readouterr().out.splitlines()
    found: dict[str, Any] = json.loads(line)
    return found


def told(mail: Any) -> list[str]:
    """The messages the peer got about its own item."""
    return [item.id for item in mail.inbox.pending_items(mail.peer)]


@pytest.mark.feature("close-survives-silent-store")
@pytest.mark.parametrize("close, miss", MISSED)
def test_a_step_the_server_missed_once_is_tried_again_and_nothing_is_left(
    landed: Any,  # noqa: F811
    mail: Any,
    naps: list[float],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    close: str,
    miss: tuple[str, StoreError],
) -> None:
    store, rows, _ = landed
    step, error = miss
    ready_to_close(landed, close)
    if step == REPORT:
        mail.inbox.settle(mail.item.id, mail.peer, "done", "answered")
    tries = missed(monkeypatch, step, error, 1)
    capsys.readouterr()
    assert run(SLUG, "done", "--commit", COMMIT) == 0
    assert len(tries) >= 2 and len(naps) == 1
    assert "left" not in said(capsys)
    assert closed(rows, close)
    assert (seat_state(store), store.claimant(SLUG, "t1")) == ("finished", None)
    assert mail.inbox.get(mail.notice.id).state == "done"
    assert mail.inbox.get(mail.item.id).state == ("done" if step == REPORT else "cancelled")
    assert len(told(mail)) == (0 if step == REPORT else 1)
    if close == "done":
        assert mail.inbox.get(doc_report.report_id(SLUG, "t1", COMMIT)).address == doc_report.address()


@pytest.mark.feature("close-survives-silent-store")
@pytest.mark.parametrize("close, step", CLOSES)
def test_a_step_the_server_never_answered_is_named_and_the_other_steps_still_run(
    landed: Any,  # noqa: F811
    mail: Any,
    naps: list[float],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    close: str,
    step: str,
) -> None:
    store, rows, _ = landed
    ready_to_close(landed, close)
    if step == REPORT:
        mail.inbox.settle(mail.item.id, mail.peer, "done", "answered")
    missed(monkeypatch, step, StoreSilent("no answer"), None)
    no_time(monkeypatch)
    capsys.readouterr()
    assert run(SLUG, "done", "--commit", COMMIT) == 0
    answer = said(capsys)
    assert [name for name in STEPS if name in answer["left"]] == [step]
    assert answer["next"].startswith("stop now") and naps == []
    assert closed(rows, close)
    assert (seat_state(store) == "finished") is (step != SEAT)
    assert (mail.inbox.get(mail.item.id).state == "pending") is (step == MAIL)
    assert (mail.inbox.get(mail.notice.id).state == "pending") is (step == NOTICES)


@pytest.mark.feature("close-survives-silent-store")
@pytest.mark.parametrize("close", ["waiting", "done"])
def test_a_second_close_finishes_what_a_silent_server_left(
    landed: Any,  # noqa: F811
    mail: Any,
    naps: list[float],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    close: str,
) -> None:
    store, rows, _ = landed
    ready_to_close(landed, close)
    with monkeypatch.context() as silent:
        missed(silent, MAIL, StoreSilent("no answer"), None)
        no_time(silent)
        assert run(SLUG, "done", "--commit", COMMIT) == 0
    assert mail.inbox.get(mail.item.id).state == "pending"
    capsys.readouterr()
    assert run(SLUG, "done", "--commit", COMMIT) == 0
    assert "left" not in said(capsys)
    assert closed(rows, close) and seat_state(store) == "finished"
    assert (mail.inbox.get(mail.item.id).state, len(told(mail))) == ("cancelled", 1)


@pytest.mark.feature("ended-agent-sender-told")
@pytest.mark.usefixtures("naps")
def test_a_sender_the_close_left_untold_is_told_once_by_the_next_pass(
    landed: Any,  # noqa: F811
    mail: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = landed[0]
    ready_to_close(landed, "waiting")
    with monkeypatch.context() as patch:
        missed(patch, REPORT, StoreSilent("no answer"), None)
        assert run(SLUG, "done", "--commit", COMMIT) == 0
    assert (mail.inbox.get(mail.item.id).state, told(mail)) == ("cancelled", [])
    for _ in range(2):
        exits.sweep(mail.inbox, SLUG, store, dict)
        assert len(told(mail)) == 1


@pytest.mark.feature("close-survives-silent-store")
@pytest.mark.parametrize("close", ["waiting", "done"])
def test_a_second_close_repeats_nothing(landed: Any, mail: Any, close: str) -> None:  # noqa: F811
    store = landed[0]
    ready_to_close(landed, close)

    def traces() -> tuple[Any, ...]:
        histories = [mail.inbox.history(entry.id) for entry in (mail.item, mail.notice)]
        reports = [item.id for item in mail.inbox.pending_items(doc_report.address())]
        return histories, told(mail), reports, store.seats.exit_of(AGENT)

    assert run(SLUG, "done", "--commit", COMMIT) == 0
    first = traces()
    assert (len(first[1]), len(first[2])) == (1, 1 if close == "done" else 0)
    assert run(SLUG, "done", "--commit", COMMIT) == 0
    assert traces() == first


@pytest.mark.feature("close-survives-silent-store")
@pytest.mark.parametrize("error", [*ERRORS, SwarmError("the ledger is not answering")])
def test_a_close_whose_task_is_not_saved_is_an_error_and_settles_nothing(
    landed: Any,  # noqa: F811
    mail: Any,
    naps: list[float],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    error: Exception,
) -> None:
    store, rows, _ = landed

    def refuse(*args: Any, **kwargs: Any) -> None:
        raise error

    monkeypatch.setattr(rows, "update_task", refuse)
    before = seat_state(store)
    capsys.readouterr()
    if isinstance(error, StoreError):
        with pytest.raises(type(error)):
            run(SLUG, "done", "--commit", COMMIT)
    else:
        assert run(SLUG, "done", "--commit", COMMIT) == 1
    assert (capsys.readouterr().out, naps) == ("", [])
    assert [mail.inbox.get(entry.id).state for entry in (mail.item, mail.notice)] == ["pending", "pending"]
    assert (seat_state(store), store.claimant(SLUG, "t1")) == (before, AGENT)
    assert before != "finished"


@pytest.mark.feature("close-survives-silent-store")
def test_any_other_error_after_the_save_still_ends_the_close(
    landed: Any,  # noqa: F811
    mail: Any,
    naps: list[float],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    missed(monkeypatch, MAIL, NotPermitted("refused"), None)
    with pytest.raises(NotPermitted):
        run(SLUG, "done", "--commit", COMMIT)
    assert naps == []


@pytest.mark.feature("close-survives-silent-store")
def test_a_retire_outside_the_close_still_raises_once_its_seat_is_free(
    landed: Any,  # noqa: F811
    mail: Any,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store = landed[0]
    [agent] = [found for found in store.agents(SLUG) if found.name == AGENT]
    missed(monkeypatch, MAIL, StoreSilent("no answer"), None)
    with pytest.raises(StoreSilent):
        cli._retire(store, SLUG, agent, "blocked its task and exited")  # pyright: ignore[reportPrivateUsage]
    assert (seat_state(store), store.claimant(SLUG, "t1")) == ("finished", None)


@pytest.mark.feature("close-survives-silent-store")
def test_a_task_with_no_doc_items_names_no_report_when_the_server_goes_silent(
    landed: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store, rows, _ = landed
    [agent] = [found for found in store.agents(SLUG) if found.name == AGENT]

    def silent(self: RedisStore, slug: str) -> None:
        raise StoreSilent("no answer")

    monkeypatch.setattr(RedisStore, "config", silent)
    no_time(monkeypatch)
    after_save = importlib.import_module(RUNNER)
    assert after_save.done(store, rows, SLUG, agent, {"id": "t1", "state": "done"}, 1) == {}


@pytest.mark.feature("close-survives-silent-store")
def test_all_steps_share_one_deadline_and_each_is_tried_at_least_once(monkeypatch: pytest.MonkeyPatch) -> None:
    after_save = importlib.import_module(RUNNER)
    clock, tries = [0.0], {"first": 0, "second": 0, "third": 0}

    def nap(seconds: float) -> None:
        clock[0] += seconds

    def silent(name: str) -> Callable[[], None]:
        def step() -> None:
            tries[name] += 1
            raise StoreSilent("no answer")

        return step

    def works() -> None:
        tries["third"] += 1

    monkeypatch.setattr(after_save, "time", SimpleNamespace(monotonic=lambda: clock[0], sleep=nap))
    steps = [("first", silent("first")), ("second", silent("second")), ("third", works)]
    assert after_save.run(steps) == {"left": after_save.LEFT.format(steps="first, second")}
    assert clock[0] == after_save.RETRY_S
    assert tries == {"first": after_save.RETRY_S / after_save.PAUSE_S + 1, "second": 1, "third": 1}
    assert after_save.run([("third", works)]) == {}
