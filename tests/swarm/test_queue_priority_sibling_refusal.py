"""Automatic merge queue priority judges each task naming the pull request as its hierarchy read returns: a sibling
whose read is refused never costs an entitled task its priority, and one entitlement reads each node once."""

from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.error import HTTPError

import pytest

from scripts.swarm import merge_queue, queue_priority
from scripts.swarm.ledger_client import LedgerClient
from scripts.swarm_ledger import ledger
from scripts.swarm_ledger.api import routes
from scripts.swarm_ledger.api.errors import APIError
from scripts.swarm_ledger.repository import sqlite as store
from tests.swarm.test_merge_queue_priority import URL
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


@pytest.fixture
def refusing(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Refusing:
    monkeypatch.setattr(ledger, "REMOTE_READ_PAUSE", 0)

    def serve(
        tasks: list[dict[str, Any]], records: list[dict[str, str]], node: str = "", refused: Refusal = missing
    ) -> list[str]:
        repository = store.SQLiteLedgerRepository(tmp_path / store.DATABASE)
        repository.import_document(SLUG, ledger_state(tasks, records, 0))
        services = as_services(SimpleNamespace(repository=repository))
        requests: list[str] = []

        def transport(slug: str, path: str, payload: dict[str, Any] | None) -> dict[str, Any]:
            requests.append(path)
            if node and path == f"hierarchy/ancestors/{node}":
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
    requests = refusing(tasks, [focus("plans/b")])
    assert entitled() is False
    assert sorted(hierarchy_reads(requests)) == [f"hierarchy/ancestors/tasks/{node}" for node in nodes]
    assert requests.count("tasks/t5") == 1
