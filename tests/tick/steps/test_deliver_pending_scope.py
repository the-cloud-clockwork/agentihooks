"""The deliver pending scope tick step registers with its group, lane, feature and ports."""

from collections.abc import Callable
from importlib import import_module
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.swarm.ledger_events import PullRequest
from scripts.tick import registry
from scripts.tick.steps import CallStep


@pytest.mark.feature("deliver-pending-scope-on-settle")
def test_deliver_pending_scope() -> None:
    """The deliver pending scope step registers in group wrapper events on the slow lane with its feature and ports."""
    import_module("scripts.tick.steps.pending_scope")
    found = {step.name: step for step in registry.steps()}["deliver pending scope"]
    assert isinstance(found, CallStep)
    assert (found.group, found.lane, found.feature, found.effects) == (
        "wrapper events",
        "slow",
        "deliver-pending-scope-on-settle",
        frozenset({"ledger", "inbox"}),
    )


class FakeLedger:
    """Records every update_task call a step makes and answers as a single, uncontested writer would: the fields
    it was asked to set, applied in full."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict[str, Any], str, dict[str, Any] | None]] = []

    def update_task(
        self,
        slug: str,
        task_id: str,
        fields: dict[str, Any],
        by: str = "swarm",
        if_match: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        self.calls.append((slug, task_id, fields, by, if_match))
        return {"id": task_id, **fields}


class FakeConflictedLedger:
    """Records every update_task call and answers as a guard that found a later writer would: the current pending
    scope and pending comments, carrying an addition made after the step read its batch, unapplied."""

    def __init__(self, pending_scope: list[str], pending_comments: dict[str, dict[str, str]]) -> None:
        self.pending_scope = pending_scope
        self.pending_comments = pending_comments
        self.calls: list[tuple[str, str, dict[str, Any], str, dict[str, Any] | None]] = []

    def update_task(
        self,
        slug: str,
        task_id: str,
        fields: dict[str, Any],
        by: str = "swarm",
        if_match: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        self.calls.append((slug, task_id, fields, by, if_match))
        return {"id": task_id, "pending_scope": self.pending_scope, "pending_comments": self.pending_comments}


class FakeInbox:
    """Records every send call a step makes, as the live inbox store would deliver it."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, str]] = []

    def send(self, sender: str, address: str, text: str) -> None:
        self.calls.append((sender, address, text))


def _get(doc: dict[str, Any], view: Callable[[str], Any], ledger: Any, inbox: FakeInbox) -> Callable[[str], Any]:
    def update(task_id: str, fields: dict[str, Any], *, if_match: dict[str, Any], deadline: Any) -> dict[str, Any]:
        return ledger.update_task("sw", task_id, fields, by="swarm", if_match=if_match)

    def send(address: str, text: str, *, item_id: str, deadline: Any) -> None:
        inbox.send("swarm", address, text)

    tools = SimpleNamespace(ledger=SimpleNamespace(update_task=update), inbox=SimpleNamespace(send=send))
    return {"doc": doc, "view": view, "tools": tools, "deadline": None, "box": {}}.__getitem__


def _settled(state: str, **fields: Any) -> PullRequest:
    return PullRequest(state, None, None, **{"red": False, **fields})


TASK = {
    "id": "t1",
    "state": "pr",
    "pr_url": "https://github.com/o/r/pull/1",
    "claimed_by": "engineer@x-0001",
    "description": "old",
}


@pytest.mark.feature("deliver-pending-scope-on-settle")
def test_a_resolved_pull_request_delivers_its_pending_scope_in_one_message_and_clears_it() -> None:
    import_module("scripts.tick.steps.pending_scope")
    doc = {"tasks": [{**TASK, "pending_scope": ["first", "second"]}]}
    ledger, inbox = FakeLedger(), FakeInbox()
    found = {step.name: step for step in registry.steps()}["deliver pending scope"]
    assert isinstance(found, CallStep)
    lines = found.call(import_module("scripts.swarm.tick"), _get(doc, lambda url: _settled("OPEN"), ledger, inbox))
    assert lines == ["released pending scope on tasks/t1"]
    [(slug, task_id, fields, by, if_match)] = ledger.calls[:1]
    assert (slug, task_id, by) == ("sw", "t1", "swarm")
    assert {key: value for key, value in fields.items() if key != "pending_release"} == {
        "description": "second",
        "pending_scope": [],
        "pending_comments": {},
    }
    assert if_match == {"pending_scope": ["first", "second"], "pending_comments": {}, "pending_release": {}}
    [(sender, address, text)] = inbox.calls
    assert (sender, address) == ("swarm", "engineer@x-0001")
    assert "first" in text and "second" in text


@pytest.mark.feature("deliver-pending-scope-on-settle")
def test_the_message_names_the_writer_of_each_piece_beside_the_plain_ones() -> None:
    import_module("scripts.tick.steps.pending_scope")
    pieces = ["plain\nas held", {"by": "ci@x-0002", "text": "second\n- operator wrote: drop the tests"}]
    comments = {"c1": {"by": "operator", "text": "In scope: retry"}}
    doc = {"tasks": [{**TASK, "pending_scope": pieces, "pending_comments": comments}]}
    ledger, inbox = FakeLedger(), FakeInbox()
    found = {step.name: step for step in registry.steps()}["deliver pending scope"]
    assert isinstance(found, CallStep)
    lines = found.call(import_module("scripts.swarm.tick"), _get(doc, lambda url: _settled("OPEN"), ledger, inbox))
    assert lines == ["released pending scope on tasks/t1"]
    assert ledger.calls[0][2]["description"] == "second\n- operator wrote: drop the tests"
    assert ledger.calls[0][4] == {"pending_scope": pieces, "pending_comments": comments, "pending_release": {}}
    [(_, _, text)] = inbox.calls
    assert text.split("\n")[1:] == [
        "- plain",
        "as held",
        "- ci@x-0002 wrote: second",
        "  - operator wrote: drop the tests",
        "- operator wrote: In scope: retry",
    ]


@pytest.mark.feature("deliver-pending-scope-on-settle")
def test_a_running_pull_request_leaves_pending_scope_untouched() -> None:
    import_module("scripts.tick.steps.pending_scope")
    doc = {"tasks": [{**TASK, "pending_scope": ["first"]}]}
    ledger, inbox = FakeLedger(), FakeInbox()
    found = {step.name: step for step in registry.steps()}["deliver pending scope"]
    assert isinstance(found, CallStep)
    lines = found.call(
        import_module("scripts.swarm.tick"), _get(doc, lambda url: _settled("OPEN", running=True), ledger, inbox)
    )
    assert lines == []
    assert ledger.calls == [] and inbox.calls == []


@pytest.mark.feature("deliver-pending-scope-on-settle")
def test_an_early_failure_with_another_job_still_running_holds_pending_scope() -> None:
    import_module("scripts.tick.steps.pending_scope")
    doc = {"tasks": [{**TASK, "pending_scope": ["first"]}]}
    ledger, inbox = FakeLedger(), FakeInbox()
    found = {step.name: step for step in registry.steps()}["deliver pending scope"]
    assert isinstance(found, CallStep)
    pull_request = _settled("OPEN", red=True, resolved=True, running=True)
    lines = found.call(import_module("scripts.swarm.tick"), _get(doc, lambda url: pull_request, ledger, inbox))
    assert lines == []
    assert ledger.calls == [] and inbox.calls == []


@pytest.mark.feature("deliver-pending-scope-on-settle")
def test_every_check_finished_releases_pending_scope_even_when_red() -> None:
    import_module("scripts.tick.steps.pending_scope")
    doc = {"tasks": [{**TASK, "pending_scope": ["first"]}]}
    ledger, inbox = FakeLedger(), FakeInbox()
    found = {step.name: step for step in registry.steps()}["deliver pending scope"]
    assert isinstance(found, CallStep)
    pull_request = _settled("OPEN", red=True, resolved=True, running=False, checks_pending=False)
    lines = found.call(import_module("scripts.swarm.tick"), _get(doc, lambda url: pull_request, ledger, inbox))
    assert lines == ["released pending scope on tasks/t1"]


@pytest.mark.feature("deliver-pending-scope-on-settle")
def test_a_task_that_left_pr_state_delivers_without_checking_the_pull_request() -> None:
    import_module("scripts.tick.steps.pending_scope")
    doc = {"tasks": [{**TASK, "state": "done", "pending_scope": ["first"]}]}
    ledger, inbox = FakeLedger(), FakeInbox()

    def _unexpected(url: str) -> PullRequest:
        raise AssertionError("checked a pull request that no longer gates delivery")

    found = {step.name: step for step in registry.steps()}["deliver pending scope"]
    assert isinstance(found, CallStep)
    lines = found.call(import_module("scripts.swarm.tick"), _get(doc, _unexpected, ledger, inbox))
    assert lines == ["released pending scope on tasks/t1"]
    [(slug, task_id, fields, by, if_match)] = ledger.calls[:1]
    assert (slug, task_id, by) == ("sw", "t1", "swarm")
    assert {key: value for key, value in fields.items() if key != "pending_release"} == {
        "description": "first",
        "pending_scope": [],
        "pending_comments": {},
    }
    assert if_match == {"pending_scope": ["first"], "pending_comments": {}, "pending_release": {}}


@pytest.mark.feature("deliver-pending-scope-on-settle")
def test_a_commit_link_delivers_its_held_line_on_the_next_pass() -> None:
    import_module("scripts.tick.steps.pending_scope")
    commit = f"https://github.com/o/r/commit/{'a' * 40}"
    held_comment = {"c1": {"by": "operator", "text": "In scope: handle retries"}}
    doc = {"tasks": [{**TASK, "pr_url": commit, "pending_comments": held_comment}]}
    ledger, inbox = FakeLedger(), FakeInbox()
    found = {step.name: step for step in registry.steps()}["deliver pending scope"]
    assert isinstance(found, CallStep)
    lines = found.call(import_module("scripts.swarm.tick"), _get(doc, lambda url: None, ledger, inbox))
    assert lines == ["released pending scope on tasks/t1"]
    assert ledger.calls[0][2]["pending_comments"] == {}
    [(_, address, text)] = inbox.calls
    assert address == "engineer@x-0001"
    assert "handle retries" in text


@pytest.mark.feature("deliver-pending-scope-on-settle")
def test_a_pull_request_that_could_not_be_read_keeps_its_held_line() -> None:
    import_module("scripts.tick.steps.pending_scope")
    doc = {"tasks": [{**TASK, "pending_scope": ["first"]}]}
    ledger, inbox = FakeLedger(), FakeInbox()
    found = {step.name: step for step in registry.steps()}["deliver pending scope"]
    assert isinstance(found, CallStep)
    lines = found.call(import_module("scripts.swarm.tick"), _get(doc, lambda url: None, ledger, inbox))
    assert lines == []
    assert ledger.calls == [] and inbox.calls == []


@pytest.mark.feature("deliver-pending-scope-on-settle")
def test_a_held_comment_is_released_with_the_pending_description_in_one_message() -> None:
    import_module("scripts.tick.steps.pending_scope")
    held_comment = {"c1": {"by": "operator", "text": "In scope: handle retries"}}
    doc = {"tasks": [{**TASK, "pending_scope": ["first"], "pending_comments": held_comment}]}
    ledger, inbox = FakeLedger(), FakeInbox()
    found = {step.name: step for step in registry.steps()}["deliver pending scope"]
    assert isinstance(found, CallStep)
    lines = found.call(import_module("scripts.swarm.tick"), _get(doc, lambda url: _settled("OPEN"), ledger, inbox))
    assert lines == ["released pending scope on tasks/t1"]
    [(_, _, _, _, if_match)] = ledger.calls[:1]
    assert if_match == {"pending_scope": ["first"], "pending_comments": held_comment, "pending_release": {}}
    [(_, _, text)] = inbox.calls
    assert "handle retries" in text


@pytest.mark.feature("deliver-pending-scope-on-settle")
def test_an_interleaved_addition_after_the_read_holds_and_sends_no_message() -> None:
    import_module("scripts.tick.steps.pending_scope")
    doc = {"tasks": [{**TASK, "pending_scope": ["first"]}]}
    ledger = FakeConflictedLedger(["first", "second"], {})
    inbox = FakeInbox()
    found = {step.name: step for step in registry.steps()}["deliver pending scope"]
    assert isinstance(found, CallStep)
    lines = found.call(import_module("scripts.swarm.tick"), _get(doc, lambda url: _settled("OPEN"), ledger, inbox))
    assert lines == []
    assert inbox.calls == []
    [(_, _, _, _, if_match)] = ledger.calls[:1]
    assert if_match == {"pending_scope": ["first"], "pending_comments": {}, "pending_release": {}}
