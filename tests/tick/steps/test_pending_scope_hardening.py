from copy import deepcopy
from importlib import import_module
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from scripts.tick import registry
from scripts.tick.steps import pending_scope

pytestmark = pytest.mark.feature("deliver-pending-scope-on-settle")


class Delivery:
    def __init__(self, tasks: list[dict[str, Any]]) -> None:
        self.doc = {"tasks": deepcopy(tasks)}
        self.updates: list[tuple[str, dict[str, Any], dict[str, Any] | None]] = []
        self.messages: dict[str, tuple[str, str]] = {}
        self.attempts: list[str] = []
        self.fail_send = False
        self.fail_clear = False
        self.deadline = Mock()
        self.view = Mock(return_value=SimpleNamespace(running=False, checks_pending=False))

    def update_task(
        self,
        task_id: str,
        fields: dict[str, Any],
        *,
        if_match: dict[str, Any] | None = None,
        deadline: Any = None,
    ) -> dict[str, Any]:
        assert deadline is self.deadline
        task = next(t for t in self.doc["tasks"] if t["id"] == task_id)
        self.updates.append((task_id, deepcopy(fields), deepcopy(if_match)))
        if any(task.get(k, [] if k == "pending_scope" else {}) != v for k, v in (if_match or {}).items()):
            return deepcopy(task)
        if self.fail_clear and fields == {"pending_release": {}}:
            raise RuntimeError("completion failed")
        task.update(deepcopy(fields))
        return deepcopy(task)

    def legacy_update(
        self, slug: str, task_id: str, fields: dict[str, Any], by: str, if_match: dict[str, Any]
    ) -> dict[str, Any]:
        return self.update_task(task_id, fields, if_match=if_match, deadline=self.deadline)

    def send(self, *args: str, item_id: str = "legacy", deadline: Any = None) -> str:
        assert deadline is self.deadline
        address, body = args[-2:]
        self.attempts.append(item_id)
        if self.fail_send:
            raise RuntimeError("send failed")
        self.messages.setdefault(item_id, (address, body))
        return item_id

    def run(self) -> list[str]:
        values = {
            "doc": deepcopy(self.doc),
            "view": self.view,
            "tools": SimpleNamespace(ledger=self, inbox=self),
            "deadline": self.deadline,
            "ledger": SimpleNamespace(update_task=self.legacy_update),
            "inbox": self,
            "slug": "sw",
            "box": {},
        }
        return pending_scope._deliver_pending_scope(import_module("scripts.swarm.tick"), values.__getitem__)


def held(task_id: str = "t1", **fields: Any) -> dict[str, Any]:
    return {
        "id": task_id,
        "state": "pr",
        "pr_url": "https://github.com/o/r/pull/1",
        "claimed_by": "engineer@one",
        "description": "original",
        "pending_scope": ["first", "second"],
        "pending_comments": {"c1": {"by": "operator", "text": "In scope: retry"}},
        **fields,
    }


@pytest.mark.feature("deliver-pending-scope-on-settle")
def test_failed_send_keeps_a_release_for_the_next_pass() -> None:
    delivery = Delivery([held()])
    delivery.fail_send = True
    with pytest.raises(RuntimeError, match="send failed"):
        delivery.run()
    task = delivery.doc["tasks"][0]
    assert task["description"] == "second"
    assert task["pending_scope"] == []
    assert task["pending_comments"] == {}
    assert task["pending_release"]
    delivery.fail_send = False
    assert delivery.run() == ["released pending scope on tasks/t1"]
    assert task["pending_release"] == {}
    assert list(delivery.messages.values()) == [
        (
            "engineer@one",
            "Scope held on tasks/t1 while its pull request checks ran is released:\n"
            "- first\n- second\n- In scope: retry",
        )
    ]
    assert delivery.attempts[0] == delivery.attempts[1]
    assert delivery.run() == []


@pytest.mark.feature("deliver-pending-scope-on-settle")
def test_interrupted_completion_retries_the_same_inbox_identity() -> None:
    delivery = Delivery([held()])
    delivery.fail_clear = True
    with pytest.raises(RuntimeError, match="completion failed"):
        delivery.run()
    assert delivery.doc["tasks"][0]["pending_release"]
    delivery.fail_clear = False
    delivery.run()
    assert len(delivery.messages) == 1
    assert len(delivery.attempts) == 2
    assert delivery.attempts[0] == delivery.attempts[1]


@pytest.mark.feature("deliver-pending-scope-on-settle")
def test_identical_later_scope_has_a_new_release_identity() -> None:
    delivery = Delivery([held()])
    delivery.run()
    delivery.doc["tasks"][0].update(pending_scope=["first", "second"], pending_comments=held()["pending_comments"])
    delivery.run()
    assert len(delivery.messages) == 2
    assert delivery.attempts[0] != delivery.attempts[1]


@pytest.mark.feature("deliver-pending-scope-on-settle")
def test_a_pending_notification_precedes_a_new_scope_batch() -> None:
    delivery = Delivery([held()])
    delivery.fail_send = True
    with pytest.raises(RuntimeError, match="send failed"):
        delivery.run()
    delivery.doc["tasks"][0]["pending_scope"] = ["later"]
    delivery.fail_send = False
    delivery.run()
    assert delivery.doc["tasks"][0]["pending_scope"] == ["later"]
    delivery.run()
    assert len(delivery.messages) == 2


@pytest.mark.parametrize("first", [{"id": "empty"}, held("running")])
@pytest.mark.feature("deliver-pending-scope-on-settle")
def test_empty_or_running_tasks_do_not_hide_later_releases(first: dict[str, Any]) -> None:
    delivery = Delivery([first, held("t2")])
    delivery.view.side_effect = lambda url: SimpleNamespace(running=url.endswith("/1"), checks_pending=False)
    delivery.doc["tasks"][1]["pr_url"] = "https://github.com/o/r/pull/2"
    assert delivery.run() == ["released pending scope on tasks/t2"]
    assert delivery.view.call_args.args == ("https://github.com/o/r/pull/2",)


@pytest.mark.feature("deliver-pending-scope-on-settle")
def test_missing_tasks_is_an_empty_pass() -> None:
    delivery = Delivery([])
    delivery.doc = {}
    assert delivery.run() == []


@pytest.mark.feature("deliver-pending-scope-on-settle")
def test_comments_only_scope_is_delivered() -> None:
    delivery = Delivery([held(pending_scope=[])])
    assert delivery.run() == ["released pending scope on tasks/t1"]
    assert list(delivery.messages.values())[0][1].endswith("\n- In scope: retry")
    assert delivery.doc["tasks"][0]["description"] == "original"


@pytest.mark.feature("deliver-pending-scope-on-settle")
def test_a_comments_only_compare_conflict_does_not_send_or_consume_scope() -> None:
    delivery = Delivery([held(pending_scope=[])])
    update = delivery.update_task

    def interleave(task_id: str, fields: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
        delivery.doc["tasks"][0]["pending_comments"]["later"] = {"by": "operator", "text": "In scope: later"}
        return update(task_id, fields, **kwargs)

    delivery.update_task = interleave
    assert delivery.run() == []
    assert delivery.messages == {}
    assert delivery.doc["tasks"][0]["pending_comments"]["later"]["text"] == "In scope: later"


@pytest.mark.feature("deliver-pending-scope-on-settle")
def test_scope_without_a_claimant_settles_without_a_notification() -> None:
    delivery = Delivery([held(claimed_by="")])
    assert delivery.run() == ["released pending scope on tasks/t1"]
    assert delivery.messages == {}
    assert delivery.doc["tasks"][0]["pending_release"] == {}
    assert delivery.doc["tasks"][0]["pending_scope"] == []


@pytest.mark.feature("deliver-pending-scope-on-settle")
def test_completion_does_not_clear_a_newer_release_receipt() -> None:
    release = {"id": "first", "address": "engineer@one", "text": "first scope"}
    later = {"id": "later", "address": "engineer@two", "text": "later scope"}
    delivery = Delivery([held(pending_scope=[], pending_comments={}, pending_release=release)])
    update = delivery.update_task

    def interleave(task_id: str, fields: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
        delivery.doc["tasks"][0]["pending_release"] = later
        return update(task_id, fields, **kwargs)

    delivery.update_task = interleave
    assert delivery.run() == []
    assert delivery.doc["tasks"][0]["pending_release"] == later
    assert delivery.messages == {"first": ("engineer@one", "first scope")}
    delivery.update_task = update
    assert delivery.run() == ["released pending scope on tasks/t1"]
    assert delivery.messages["later"] == ("engineer@two", "later scope")


@pytest.mark.feature("deliver-pending-scope-on-settle")
@pytest.mark.parametrize("field", ["pending_scope", "pending_comments"])
def test_an_unclaimed_conflicted_batch_is_not_reported_as_released(field: str) -> None:
    delivery = Delivery([held(claimed_by="", pending_scope=[], pending_comments={}, pending_release={})])
    delivery.doc["tasks"][0][field] = (
        ["first"] if field == "pending_scope" else {"first": {"by": "operator", "text": "first"}}
    )
    update = delivery.update_task

    def interleave(task_id: str, fields: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
        task = delivery.doc["tasks"][0]
        if field == "pending_scope":
            task[field].append("later")
        else:
            task[field]["later"] = {"by": "operator", "text": "later"}
        return update(task_id, fields, **kwargs)

    delivery.update_task = interleave
    assert delivery.run() == []
    assert delivery.messages == {}
    assert len(delivery.doc["tasks"][0][field]) == 2


@pytest.mark.feature("deliver-pending-scope-on-settle")
def test_a_retried_release_does_not_hide_the_next_task() -> None:
    release = {"id": "retry", "address": "engineer@one", "text": "retry scope"}
    delivery = Delivery(
        [held("retry-task", pending_scope=[], pending_comments={}, pending_release=release), held("next-task")]
    )
    assert delivery.run() == ["released pending scope on tasks/retry-task", "released pending scope on tasks/next-task"]
    assert len(delivery.messages) == 2
    assert delivery.messages["retry"] == ("engineer@one", "retry scope")


@pytest.mark.feature("deliver-pending-scope-on-settle")
def test_pending_scope_step_declares_ledger_and_inbox_ports() -> None:
    step = next(s for s in registry.steps() if s.name == "deliver pending scope")
    assert step.effects == frozenset({"ledger", "inbox"})


@pytest.mark.feature("deliver-pending-scope-on-settle")
def test_pending_scope_step_uses_ports_without_raw_backends() -> None:
    delivery = Delivery([held()])
    values = {
        "doc": delivery.doc,
        "view": delivery.view,
        "tools": SimpleNamespace(ledger=delivery, inbox=delivery),
        "deadline": delivery.deadline,
    }
    assert pending_scope._deliver_pending_scope(None, values.__getitem__) == ["released pending scope on tasks/t1"]
