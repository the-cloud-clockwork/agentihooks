"""The deliver pending scope tick step registers with its group, lane, feature and ports."""

from importlib import import_module

import pytest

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
        frozenset(),
    )


class FakeLedger:
    """Records every update_task call a step makes, as the live ledger client would apply it."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, dict, str]] = []

    def update_task(self, slug: str, task_id: str, fields: dict, by: str = "swarm") -> None:
        self.calls.append((slug, task_id, fields, by))


class FakeInbox:
    """Records every send call a step makes, as the live inbox store would deliver it."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, str, str]] = []

    def send(self, sender: str, address: str, text: str) -> None:
        self.calls.append((sender, address, text))


class FakePullRequest:
    """A PR-checks view answer carrying only the resolved flag the step reads."""

    def __init__(self, resolved: bool) -> None:
        self.resolved = resolved


def _get(doc: dict, view, ledger: FakeLedger, inbox: FakeInbox):
    values = {"doc": doc, "view": view, "ledger": ledger, "inbox": inbox, "slug": "sw", "box": {}}
    return values.__getitem__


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
    lines = found.call(import_module("scripts.swarm.tick"), _get(doc, lambda url: FakePullRequest(True), ledger, inbox))
    assert lines == ["released pending scope on tasks/t1"]
    assert ledger.calls == [("sw", "t1", {"description": "second", "pending_scope": []}, "swarm")]
    [(sender, address, text)] = inbox.calls
    assert (sender, address) == ("swarm", "engineer@x-0001")
    assert "first" in text and "second" in text


@pytest.mark.feature("deliver-pending-scope-on-settle")
def test_an_unresolved_pull_request_leaves_pending_scope_untouched() -> None:
    import_module("scripts.tick.steps.pending_scope")
    doc = {"tasks": [{**TASK, "pending_scope": ["first"]}]}
    ledger, inbox = FakeLedger(), FakeInbox()
    found = {step.name: step for step in registry.steps()}["deliver pending scope"]
    assert isinstance(found, CallStep)
    lines = found.call(
        import_module("scripts.swarm.tick"), _get(doc, lambda url: FakePullRequest(False), ledger, inbox)
    )
    assert lines == []
    assert ledger.calls == [] and inbox.calls == []


@pytest.mark.feature("deliver-pending-scope-on-settle")
def test_a_task_that_left_pr_state_delivers_without_checking_the_pull_request() -> None:
    import_module("scripts.tick.steps.pending_scope")
    doc = {"tasks": [{**TASK, "state": "done", "pending_scope": ["first"]}]}
    ledger, inbox = FakeLedger(), FakeInbox()

    def _unexpected(url: str) -> None:
        raise AssertionError("checked a pull request that no longer gates delivery")

    found = {step.name: step for step in registry.steps()}["deliver pending scope"]
    assert isinstance(found, CallStep)
    lines = found.call(import_module("scripts.swarm.tick"), _get(doc, _unexpected, ledger, inbox))
    assert lines == ["released pending scope on tasks/t1"]
    assert ledger.calls == [("sw", "t1", {"description": "first", "pending_scope": []}, "swarm")]
