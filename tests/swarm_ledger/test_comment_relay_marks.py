"""No writer of a comment can send the marks of a relay: every write route refuses or drops them, and only the relay
op, whose quote the ledger verifies, stores them."""

import json
import uuid
from pathlib import Path
from typing import Any

import pytest

from hooks.context import operator_words
from tests.swarm_ledger.test_api_v1 import authority_live, live
from tests.swarm_ledger.test_ledger_authority import MASTER, SLUG, WORKER, agent_headers, core, send
from tests.test_swarm_v2_tasks_api import TASK as WORKER_TASK
from tests.test_swarm_v2_tasks_api import World

__all__ = ["authority_live", "live"]

WORDS = "Add the retry of failed sends"
MARKS = {"relayed_by": MASTER, "relayed_from": "master pane", "quote": WORDS}
V1 = f"/api/v1/ledgers/{SLUG}"
PAGE_ROUTES = [f"{V1}/saves", f"/api/{SLUG}"]
TASK = "t1"


@pytest.fixture
def ledger(live: dict[str, Any]) -> dict[str, Any]:
    """The served ledger with one task whose pull request is open."""
    fields = {"state": "pr", "claimed_by": WORKER, "pr_url": "https://github.com/o/r/pull/9"}
    ops = [
        {"op": "join", "id": "join-worker", "by": WORKER},
        {"op": "join", "id": "join-master", "by": MASTER, "role": "orchestrator"},
        {"op": "task_add", "id": "seed-task", "by": "swarm", "task": TASK, "title": "one", "lane": "eng"},
        {"op": "task_update", "id": "seed-pr", "by": "swarm", "item": f"tasks/{TASK}", "fields": fields},
    ]
    _, rejected = core.sync(SLUG, ops=ops)
    assert rejected == []
    assert task()["state"] == "pr"
    return live


def task() -> dict[str, Any]:
    state, _ = core.sync(SLUG)
    found: dict[str, Any] = next(row for row in state["tasks"] if row["id"] == TASK)
    return found


def entries() -> list[dict[str, Any]]:
    """Every comment the ledger stores for the task, on its thread or held until the checks end."""
    return [*task()["comments"], *task().get("pending_comments", {}).values()]


def comment(**fields: Any) -> dict[str, Any]:
    return {"op": "add", "id": "c1", "thread": f"tasks/{TASK}/comments", "text": WORDS, **fields}


def write(ledger: dict[str, Any], method: str, path: str, op: dict[str, Any], agent: str = "") -> tuple[int, str]:
    identity = agent_headers(ledger, agent) if agent else {"X-Ledger-Token": ledger["admin"]}
    body = {"ops": [op]} if method == "PUT" else {"ops": [op], "operation_id": uuid.uuid4().hex}
    status, data, _ = send(
        ledger, method, path, json.dumps(body).encode(), **{"Content-Type": "application/json", **identity}
    )
    return status, data.decode()


@pytest.mark.parametrize("path", PAGE_ROUTES)
@pytest.mark.parametrize("agent", [WORKER, ""], ids=["agent", "operator"])
@pytest.mark.feature("hold-scope-pending-pull-request-checks")
def test_a_comment_saved_through_the_page_never_carries_relay_marks(
    ledger: dict[str, Any], path: str, agent: str
) -> None:
    status, answer = write(ledger, "PUT", path, comment(**MARKS, **({"by": agent} if agent else {})), agent)
    assert entries() == []
    assert (status, "only a relay" in answer) == (400, True)


@pytest.mark.parametrize(("method", "path"), [*(("PUT", path) for path in PAGE_ROUTES), ("POST", f"{V1}/operations")])
@pytest.mark.feature("hold-scope-pending-pull-request-checks")
def test_every_write_route_refuses_the_same_marked_comment(ledger: dict[str, Any], method: str, path: str) -> None:
    status, _ = write(ledger, method, path, comment(by=WORKER, **MARKS), WORKER)
    assert entries() == []
    assert status == 400


@pytest.mark.feature("hold-scope-pending-pull-request-checks")
def test_the_worker_route_takes_no_marks_with_a_progress_comment(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    world = World(monkeypatch, tmp_path)
    agent, token = world.worker()
    body = {"operation_id": "progress-1", "task_generation": 1, "text": WORDS}
    path = f"/v2/tasks/{WORKER_TASK}/progress"
    assert world.call("POST", path, token, {**body, **MARKS})[1]["error_class"] == "invalid_request"
    assert world.task()["comments"] == []
    assert world.call("POST", path, token, body)[0] == 200
    assert [(entry["by"], entry["text"], entry.keys() & MARKS.keys()) for entry in world.task()["comments"]] == [
        (agent.name, WORDS, set())
    ]


@pytest.mark.feature("hold-scope-pending-pull-request-checks")
def test_a_task_update_through_the_page_drops_the_marks(ledger: dict[str, Any]) -> None:
    held = {"c1": {"by": "operator", "text": WORDS, **MARKS}}
    op = {"op": "task_update", "id": "u1", "by": WORKER, "item": f"tasks/{TASK}", "fields": {"pending_comments": held}}
    assert write(ledger, "PUT", PAGE_ROUTES[0], op)[0] == 200
    assert entries() == [{"by": WORKER, "text": WORDS}]


@pytest.mark.parametrize("mark", sorted(MARKS))
@pytest.mark.parametrize("kind", ["add", "edit", "delete"])
@pytest.mark.feature("hold-scope-pending-pull-request-checks")
def test_each_mark_alone_is_refused_on_every_change_of_a_comment(kind: str, mark: str) -> None:
    with pytest.raises(ValueError, match="only a relay"):
        core.check_body({"ops": [{**comment(by=WORKER), "op": kind, mark: MARKS[mark]}]})


@pytest.mark.feature("hold-scope-pending-pull-request-checks")
def test_a_relay_with_a_verified_quote_keeps_its_marks(ledger: dict[str, Any]) -> None:
    operator_words.record(MASTER, WORDS)
    op = {"op": "relay", "id": "r1", "by": MASTER, "item": f"tasks/{TASK}", "text": WORDS, "quote": WORDS}
    _, ops = core.check_body({"ops": [op]})
    assert core.sync(SLUG, ops=ops)[1] == []
    assert entries() == [{"by": "operator", "text": WORDS, **MARKS}]


@pytest.mark.parametrize("path", PAGE_ROUTES)
@pytest.mark.feature("hold-scope-pending-pull-request-checks")
def test_a_comment_the_operator_types_on_the_page_is_stored_as_his(ledger: dict[str, Any], path: str) -> None:
    text = "In scope: add the retry"
    assert write(ledger, "PUT", path, comment(text=text))[0] == 200
    assert entries() == [{"by": "operator", "text": text}]
