"""Automatic merge queue priority judges each task naming the pull request as its hierarchy read returns: a sibling
whose read is refused never costs an entitled task its priority, and one entitlement reads each node once."""

from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any, cast
from urllib.error import HTTPError

import pytest

from scripts.swarm import merge_queue, queue_priority
from scripts.swarm.ledger_client import LedgerClient
from scripts.swarm_ledger import ledger
from scripts.swarm_ledger.api import routes
from scripts.swarm_ledger.api.errors import APIError
from scripts.swarm_ledger.repository import sqlite as store
from scripts.tick import view
from tests.swarm.test_merge_queue_priority import URL
from tests.swarm.test_merge_queue_priority import unlimited_admission as unlimited_admission
from tests.swarm.test_queue_priority import priority
from tests.swarm.test_queue_priority_scoped_read import (
    MERGED,
    OTHER,
    SLICED,
    SLUG,
    TARGET,
    entitled,
    focus,
    hierarchy_reads,
    ledger_state,
    refusal,
    route,
)
from tests.swarm_ledger.api_fakes import as_services

_fixture = priority
pytestmark = pytest.mark.unit
LATER = {**OTHER, "id": "u8"}
Refusal = Callable[[str], Exception]
Refusing = Callable[..., list[str]]


def missing(path: str) -> Exception:
    return refusal(path, 404, "resource_missing")


REFUSALS = [
    pytest.param(missing, id="node-missing-from-the-hierarchy"),
    pytest.param(lambda path: refusal(path, 409, "revision_conflict"), id="conflict"),
    pytest.param(lambda path: TimeoutError("timed out"), id="timeout"),
]


def timed_out(path: str) -> Exception:
    return TimeoutError(f"timed out reading {path}")


def queue(priority: SimpleNamespace, step: Callable[[], Any] | None) -> dict[str, Any]:
    return merge_queue.operate("queue", URL, run=priority.queue.run, priority=step)


def entries(priority: SimpleNamespace) -> list[str]:
    return [entry["pullRequest"]["id"] for entry in priority.queue.entries]


def refreshed(priority: SimpleNamespace) -> list[str]:
    return queue_priority.refresh(priority.store, SLUG, [], LedgerClient())


def automatic_on_queue(priority: SimpleNamespace) -> None:
    queue(priority, lambda: queue_priority.automatic(priority.store, SLUG, URL, LedgerClient()))


def deferred_then_refreshed(priority: SimpleNamespace) -> None:
    queue(priority, None)
    queue_priority.Deferred(priority.store, SLUG).add(URL)
    assert refreshed(priority) == [f"applied the queue priority an offline pass deferred to {URL}"]


@pytest.fixture
def held() -> Iterator[view.Held]:
    pass_view = view.Held(view=cast(Any, None), renew=lambda: cast(Any, None))
    token = view.HELD.set(pass_view)
    yield pass_view
    view.HELD.reset(token)


@pytest.fixture
def refusing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Refusing:
    monkeypatch.setattr(ledger, "REMOTE_READ_PAUSE", 0)

    def serve(
        tasks: list[dict[str, Any]],
        records: list[dict[str, str]],
        node: str = "",
        refused: Refusal = missing,
        read: str = "hierarchy/ancestors/",
    ) -> list[str]:
        repository = store.SQLiteLedgerRepository(tmp_path / store.DATABASE)
        repository.import_document(SLUG, ledger_state(tasks, records, 0))
        services = as_services(SimpleNamespace(repository=repository))
        requests: list[str] = []

        def transport(slug: str, path: str, payload: dict[str, Any] | None) -> dict[str, Any]:
            requests.append(path)
            if node and path == f"{read}{node}":
                raise refused(path)
            try:
                return routes.ledger_read(services, slug, path.partition("?")[0], routes.pagination(path))
            except APIError as exc:
                raise refusal(path, exc.status, exc.code) from None

        route(monkeypatch, transport)
        return requests

    return serve


@pytest.mark.feature("merge-priority-refused-sibling-read")
@pytest.mark.parametrize("refused", REFUSALS)
@pytest.mark.parametrize(
    ("tasks", "node"),
    [
        pytest.param([OTHER, SLICED], "tasks/t8", id="refused-sibling-first"),
        pytest.param([SLICED, LATER], "tasks/u8", id="refused-sibling-last"),
    ],
)
def test_a_focused_task_keeps_its_priority_when_a_sibling_read_is_refused(
    priority: SimpleNamespace, refusing: Refusing, tasks: list[dict[str, Any]], node: str, refused: Refusal
) -> None:
    refusing(tasks, [focus("phases/p")], node, refused)
    result = merge_queue.operate(
        "queue",
        URL,
        run=priority.queue.run,
        priority=lambda: queue_priority.automatic(priority.store, SLUG, URL, LedgerClient()),
    )
    assert result["queued"] is True
    assert "priority_error" not in result
    assert [entry["pullRequest"]["id"] for entry in priority.queue.entries] == ["P1", "P9", "P2", "P3"]


@pytest.mark.feature("merge-priority-refused-sibling-read")
def test_the_first_entitled_task_answers_before_its_siblings_are_read(refusing: Refusing) -> None:
    requests = refusing([SLICED, LATER], [focus("phases/p")], "tasks/u8")
    assert entitled() is True
    assert hierarchy_reads(requests) == ["hierarchy/ancestors/tasks/t9"]


@pytest.mark.feature("merge-priority-refused-sibling-read")
def test_a_refused_read_is_raised_when_no_other_task_is_entitled(refusing: Refusing) -> None:
    refusing([OTHER, SLICED], [focus("phases/q")], "tasks/t8")
    with pytest.raises(HTTPError) as raised:
        entitled()
    assert raised.value.code == 404


COVERING = "freezes?task="


@pytest.mark.feature("merge-priority-refused-sibling-read")
@pytest.mark.parametrize("refused", REFUSALS)
@pytest.mark.parametrize(
    ("tasks", "task"),
    [
        pytest.param([OTHER, SLICED], "t8", id="refused-sibling-first"),
        pytest.param([SLICED, LATER], "u8", id="refused-sibling-last"),
    ],
)
def test_a_focused_task_keeps_its_priority_when_a_sibling_covering_freezes_read_is_refused(
    priority: SimpleNamespace, refusing: Refusing, tasks: list[dict[str, Any]], task: str, refused: Refusal
) -> None:
    refusing(tasks, [focus("phases/p")], task, refused, COVERING)
    result = queue(priority, lambda: queue_priority.automatic(priority.store, SLUG, URL, LedgerClient()))
    assert result["queued"] is True
    assert "priority_error" not in result
    assert entries(priority) == ["P1", "P9", "P2", "P3"]


@pytest.mark.feature("merge-priority-refused-sibling-read")
@pytest.mark.parametrize("refused", REFUSALS)
@pytest.mark.parametrize(
    "tasks",
    [pytest.param([OTHER, SLICED], id="refused-task-first"), pytest.param([SLICED, OTHER], id="refused-task-last")],
)
def test_a_refused_covering_freezes_read_is_raised_when_no_other_task_is_entitled(
    refusing: Refusing, tasks: list[dict[str, Any]], refused: Refusal
) -> None:
    requests = refusing(tasks, [focus("phases/q")], "t8", refused, COVERING)
    injected = refused(f"{COVERING}t8")
    with pytest.raises(type(injected)) as raised:
        entitled()
    assert getattr(raised.value, "code", None) == getattr(injected, "code", None)
    assert {path for path in requests if path.startswith(COVERING)} == {f"{COVERING}t8", f"{COVERING}t9"}


@pytest.mark.feature("merge-priority-refused-sibling-read")
@pytest.mark.parametrize(
    ("tasks", "nodes"),
    [
        pytest.param([MERGED, {**MERGED, "id": "t8"}, TARGET], ["t5", "t8", "t9"], id="two-tasks-merged-into-one"),
        pytest.param([MERGED, {**TARGET, "pr_url": URL}], ["t5", "t9"], id="the-target-names-the-pull-request"),
    ],
)
def test_one_entitlement_reads_a_shared_merged_into_target_once(
    refusing: Refusing, tasks: list[dict[str, Any]], nodes: list[str]
) -> None:
    requests = refusing([{**task, "follow_up": True} for task in tasks], [focus("plans/a")])
    assert entitled() is False
    assert sorted(hierarchy_reads(requests)) == [f"hierarchy/ancestors/tasks/{node}" for node in nodes]
    assert requests.count("tasks/t5") == 1


@pytest.mark.feature("merge-priority-refused-sibling-read")
def test_one_entitlement_asks_a_refused_shared_merged_into_target_once(refusing: Refusing) -> None:
    requests = refusing([MERGED, {**MERGED, "id": "t8"}, TARGET], [focus("plans/a")], "tasks/t5")
    with pytest.raises(HTTPError) as raised:
        entitled()
    assert raised.value.code == 404
    assert sorted(hierarchy_reads(requests)) == [
        "hierarchy/ancestors/tasks/t5",
        "hierarchy/ancestors/tasks/t8",
        "hierarchy/ancestors/tasks/t9",
    ]


@pytest.mark.feature("merge-priority-refused-sibling-read")
def test_a_focused_task_judged_after_a_timeout_in_an_offline_pass_is_deferred_to_the_next_pass(
    priority: SimpleNamespace, refusing: Refusing, held: view.Held
) -> None:
    refusing([OTHER, SLICED], [focus("phases/p")], "tasks/t8", timed_out)
    result = queue(priority, lambda: queue_priority.automatic(priority.store, SLUG, URL, LedgerClient()))
    assert held.offline is True
    assert "priority_error" not in result
    assert result["priority"] == {"url": URL, "deferred": queue_priority.DEFERRED_NOTE}
    assert priority.store.redis.smembers(priority.store.key(SLUG, queue_priority.DEFERRED)) == {URL}
    assert entries(priority) == ["P1", "P2", "P3", "P9"]
    view.HELD.set(None)
    assert refreshed(priority) == [f"applied the queue priority an offline pass deferred to {URL}"]
    assert entries(priority) == ["P1", "P9", "P2", "P3"]
    assert queue_priority.Deferred(priority.store, SLUG).urls() == []


@pytest.mark.feature("merge-priority-refused-sibling-read")
def test_a_deferred_priority_waits_while_the_ledger_stays_offline(
    priority: SimpleNamespace, refusing: Refusing, held: view.Held
) -> None:
    requests = refusing([SLICED], [focus("phases/p")])
    queue(priority, None)
    deferred = queue_priority.Deferred(priority.store, SLUG)
    deferred.add(URL)
    held.offline = True
    assert refreshed(priority) == []
    assert deferred.urls() == [URL]
    assert entries(priority) == ["P1", "P2", "P3", "P9"]
    assert requests == []


@pytest.mark.feature("merge-priority-refused-sibling-read")
@pytest.mark.parametrize(
    "prioritize",
    [pytest.param(automatic_on_queue, id="automatic"), pytest.param(deferred_then_refreshed, id="deferred")],
)
def test_a_displaced_claimant_hears_the_queue_priority_came_from_the_swarm(
    priority: SimpleNamespace,
    refusing: Refusing,
    monkeypatch: pytest.MonkeyPatch,
    prioritize: Callable[[SimpleNamespace], None],
) -> None:
    sent: list[tuple[Any, ...]] = []
    monkeypatch.setattr(
        queue_priority, "InboxStore", lambda redis: SimpleNamespace(send=lambda *args, **flags: sent.append(args))
    )
    split = {**SLICED, "pr_url": URL[:-1] + "2", "split_pulls": [URL], "claimed_by": "eng@2"}
    refusing([split], [focus("phases/p")])
    prioritize(priority)
    assert entries(priority) == ["P1", "P9", "P2", "P3"]
    assert [(sender, claimant) for sender, claimant, _ in sent] == [("swarm", "eng@2")]


@pytest.mark.feature("merge-priority-refused-sibling-read")
def test_a_refresh_without_a_ledger_keeps_the_deferred_priority(priority: SimpleNamespace) -> None:
    queue(priority, None)
    deferred = queue_priority.Deferred(priority.store, SLUG)
    deferred.add(URL)
    assert queue_priority.refresh(priority.store, SLUG, []) == []
    assert deferred.urls() == [URL]
    assert entries(priority) == ["P1", "P2", "P3", "P9"]


@pytest.mark.feature("merge-priority-refused-sibling-read")
def test_a_deferred_priority_no_task_entitles_any_more_is_dropped(
    priority: SimpleNamespace, refusing: Refusing
) -> None:
    refusing([SLICED], [focus("plans/b")])
    queue(priority, None)
    deferred = queue_priority.Deferred(priority.store, SLUG)
    deferred.add(URL)
    assert refreshed(priority) == []
    assert deferred.urls() == []
    assert entries(priority) == ["P1", "P2", "P3", "P9"]


@pytest.mark.feature("merge-priority-refused-sibling-read")
def test_a_deferred_priority_whose_pull_request_left_the_queue_is_dropped_unread(
    priority: SimpleNamespace, refusing: Refusing
) -> None:
    requests = refusing([SLICED], [focus("phases/p")])
    deferred = queue_priority.Deferred(priority.store, SLUG)
    deferred.add(URL)
    assert refreshed(priority) == []
    assert deferred.urls() == []
    assert entries(priority) == ["P1", "P2", "P3"]
    assert requests == []


@pytest.mark.feature("merge-priority-refused-sibling-read")
def test_a_deferred_priority_whose_read_is_refused_is_dropped_with_the_refusal(
    priority: SimpleNamespace, refusing: Refusing
) -> None:
    refusing([SLICED], [focus("phases/p")], "tasks/t9")
    queue(priority, None)
    deferred = queue_priority.Deferred(priority.store, SLUG)
    deferred.add(URL)
    assert refreshed(priority) == [
        f"could not apply the queue priority an offline pass deferred to {URL}: HTTP Error 404: resource_missing"
    ]
    assert deferred.urls() == []
    assert entries(priority) == ["P1", "P2", "P3", "P9"]
