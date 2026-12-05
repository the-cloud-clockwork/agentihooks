"""Automatic merge queue priority decides entitlement from the hierarchy rows above the tasks naming the pull request,
read through the real ledger read route over a SQLite repository, never from the whole hierarchy."""

import io
import json
from collections.abc import Callable
from email.message import Message
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from urllib.error import HTTPError
from urllib.parse import urlencode

import pytest

from scripts.swarm import ledger_client, merge_queue, queue_priority
from scripts.swarm.ledger_client import LedgerClient
from scripts.swarm_ledger import ledger
from scripts.swarm_ledger.api import resources, routes
from scripts.swarm_ledger.api.client import ResourceClient
from scripts.swarm_ledger.api.errors import APIError
from scripts.swarm_ledger.repository import sqlite as store
from tests.swarm.test_merge_queue_priority import URL
from tests.swarm.test_merge_queue_priority import unlimited_admission as unlimited_admission
from tests.swarm.test_queue_priority import priority
from tests.swarm_ledger.api_fakes import as_services

_fixture = priority
pytestmark = pytest.mark.unit
SLUG = "sw"
SLICED = {"id": "t9", "phase": "p", "slice": "slices/s", "lane": "eng", "pr_url": URL, "state": "pr"}
OTHER = {"id": "t8", "phase": "q", "lane": "eng", "pr_url": URL, "state": "pr"}
MERGED = {"id": "t9", "merged_into": "t5", "lane": "eng", "pr_url": URL, "state": "done"}
TARGET = {"id": "t5", "phase": "p", "slice": "slices/s", "lane": "eng", "state": "open"}
Transport = Callable[[str, str, dict[str, Any] | None], dict[str, Any]]
Served = Callable[..., list[str]]


def focus(target: str) -> dict[str, str]:
    return {"verb": "focus", "target": target}


def freeze(target: str) -> dict[str, str]:
    return {"verb": "freeze", "target": target}


def ledger_state(tasks: list[dict[str, Any]], records: list[dict[str, str]], filler: int) -> dict[str, Any]:
    return {
        "plans": [{"id": "a"}, {"id": "b"}],
        "phases": [{"id": "p", "plan": "plans/a"}, {"id": "q", "plan": "plans/b"}],
        "slices": [{"id": "s", "phase": "phases/p"}],
        "tasks": [*tasks, *({"id": f"f{n}", "phase": "q", "state": "open"} for n in range(filler))],
        "freezes": [{"id": f"z{n}", "by": "operator", "at": 1, "reason": "", **row} for n, row in enumerate(records)],
        "_meta": {"rev": 1},
    }


def refusal(path: str, status: int, code: str) -> HTTPError:
    body = io.BytesIO(json.dumps({"error": {"code": code, "message": code}}).encode())
    return HTTPError(path, status, code, Message(), body)


def route(monkeypatch: pytest.MonkeyPatch, transport: Transport) -> None:
    monkeypatch.setattr(ledger_client, "_ledger", lambda: ledger)
    monkeypatch.setattr(
        ledger, "client", lambda slug, timeout=10: ResourceClient("http://ledger.invalid", {}, timeout, transport)
    )


@pytest.fixture
def served(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Served:
    def serve(tasks: list[dict[str, Any]], records: list[dict[str, str]], filler: int = 0) -> list[str]:
        repository = store.SQLiteLedgerRepository(tmp_path / store.DATABASE)
        repository.import_document(SLUG, ledger_state(tasks, records, filler))
        services = as_services(SimpleNamespace(repository=repository))
        requests: list[str] = []

        def transport(slug: str, path: str, payload: dict[str, Any] | None) -> dict[str, Any]:
            requests.append(path)
            try:
                return routes.ledger_read(services, slug, path.partition("?")[0], routes.pagination(path))
            except APIError as exc:
                raise refusal(path, exc.status, exc.code) from None

        route(monkeypatch, transport)
        return requests

    return serve


def entitled() -> bool:
    client = LedgerClient()
    return queue_priority.entitled(client, SLUG, client.tasks_targeting(SLUG, URL))


def hierarchy_reads(requests: list[str]) -> list[str]:
    return [path for path in requests if path.startswith("hierarchy")]


def ancestors(node: str) -> list[dict[str, Any]]:
    return LedgerClient().ancestors(SLUG, node)


@pytest.mark.feature("merge-priority-scoped-entitlement-read")
@pytest.mark.parametrize(
    ("tasks", "records", "prioritized"),
    [
        pytest.param([SLICED], [focus("slices/s")], True, id="slice-focus"),
        pytest.param([SLICED], [focus("phases/p")], True, id="phase-focus-over-the-slice"),
        pytest.param([SLICED], [focus("plans/a")], True, id="plan-focus-three-levels-up"),
        pytest.param([SLICED], [focus("plans/b")], False, id="another-plan"),
        pytest.param([{**SLICED, "kind": "ops"}], [focus("kind:ops")], True, id="kind-selector"),
        pytest.param([{**SLICED, "kind": "ops"}], [focus("kind:research")], False, id="other-kind"),
        pytest.param([SLICED], [focus("phases/p"), freeze("lane:eng")], True, id="lane-freeze-farther-than-focus"),
        pytest.param([SLICED], [focus("plans/a"), freeze("slices/s")], False, id="slice-freeze-nearer-than-focus"),
        pytest.param([SLICED], [focus("slices/s"), freeze("plans/a")], True, id="slice-focus-nearer-than-freeze"),
        pytest.param([{**SLICED, "frozen": True}], [focus("phases/p")], False, id="explicit-frozen"),
        pytest.param(
            [{**SLICED, "frozen": False}], [focus("plans/a"), freeze("slices/s")], True, id="explicit-unfrozen"
        ),
        pytest.param([MERGED, TARGET], [focus("phases/p")], True, id="merged-into-a-focused-phase"),
        pytest.param([MERGED, TARGET], [focus("plans/a")], True, id="merged-into-a-focused-plan"),
        pytest.param([MERGED, TARGET], [focus("tasks/t5")], True, id="merged-into-a-focused-task"),
        pytest.param([MERGED, TARGET], [focus("plans/a"), freeze("slices/s")], False, id="merged-into-a-frozen-slice"),
        pytest.param([MERGED], [focus("tasks/t5")], True, id="merged-into-a-task-the-ledger-lost"),
        pytest.param([MERGED], [focus("phases/p")], False, id="merged-into-a-lost-task-under-no-focus"),
        pytest.param([OTHER, SLICED], [focus("phases/p")], True, id="second-task-focused"),
        pytest.param([OTHER], [focus("phases/p")], False, id="only-task-unfocused"),
    ],
)
def test_entitlement_keeps_every_priority_semantic(
    served: Served, tasks: list[dict[str, Any]], records: list[dict[str, str]], prioritized: bool
) -> None:
    served(tasks, records)
    assert entitled() is prioritized


@pytest.mark.feature("merge-priority-scoped-entitlement-read")
@pytest.mark.parametrize(
    ("tasks", "records", "prioritized"),
    [
        pytest.param([{**SLICED, "rank": "urgent"}], [freeze("phases/p")], True, id="urgent"),
        pytest.param([SLICED], [freeze("phases/q")], False, id="no-focus"),
    ],
)
def test_urgency_or_no_focus_decides_without_a_hierarchy_read(
    served: Served, tasks: list[dict[str, Any]], records: list[dict[str, str]], prioritized: bool
) -> None:
    requests = served(tasks, records)
    assert entitled() is prioritized
    assert hierarchy_reads(requests) == []


@pytest.mark.feature("merge-priority-scoped-entitlement-read")
def test_one_queue_call_reads_the_hierarchy_once_per_task_naming_the_pull_request(
    priority: SimpleNamespace, served: Served
) -> None:
    requests = served([SLICED], [focus("plans/a")], filler=600)
    result = merge_queue.operate(
        "queue",
        URL,
        run=priority.queue.run,
        priority=lambda: queue_priority.automatic(priority.store, SLUG, URL, LedgerClient()),
    )
    assert result["queued"] is True
    assert "priority_error" not in result
    assert [entry["pullRequest"]["id"] for entry in priority.queue.entries] == ["P1", "P9", "P2", "P3"]
    assert len(hierarchy_reads(requests)) == 1


@pytest.mark.feature("merge-priority-scoped-entitlement-read")
def test_a_merged_task_adds_one_read_for_the_task_it_merged_into(served: Served) -> None:
    requests = served([MERGED, TARGET], [focus("plans/a")])
    assert entitled() is True
    assert hierarchy_reads(requests) == [
        "hierarchy/ancestors/tasks/t9",
        "hierarchy/ancestors/tasks/t5",
    ]


@pytest.mark.feature("merge-priority-scoped-entitlement-read")
def test_the_ancestors_read_answers_the_rows_above_a_node(served: Served) -> None:
    requests = served([SLICED], [])
    rows = ancestors("tasks/t9")
    assert [(row["node"], row["parent"]) for row in rows] == [
        ("plans/a", None),
        ("phases/p", "plans/a"),
        ("slices/s", "phases/p"),
    ]
    assert requests == ["hierarchy/ancestors/tasks/t9"]


@pytest.mark.feature("merge-priority-scoped-entitlement-read")
@pytest.mark.parametrize("node", ["tasks/gone", "tasks/t9?state=open"])
def test_the_ancestors_read_of_a_node_the_hierarchy_lacks_is_refused(served: Served, node: str) -> None:
    requests = served([SLICED], [])
    with pytest.raises(HTTPError) as raised:
        ancestors(node)
    assert raised.value.code == 404
    assert len(requests) == 1


UNRELATED = [focus("lane:ci"), focus("tasks/t1"), freeze("lane:ci"), freeze("kind:research"), freeze("tasks/t2")]


def covering(task: str) -> list[dict[str, Any]]:
    rows = ledger.resource(SLUG, f"freezes?{urlencode({'task': task})}")
    assert isinstance(rows, list)
    return rows


def freeze_reads(requests: list[str]) -> list[str]:
    return [path for path in requests if path.partition("?")[0] == "freezes"]


@pytest.mark.feature("merge-priority-scoped-freeze-read")
@pytest.mark.parametrize(
    ("tasks", "records", "prioritized"),
    [
        pytest.param([SLICED], [focus("slices/s"), *UNRELATED], True, id="slice-focus"),
        pytest.param([SLICED], [focus("plans/a"), freeze("slices/s"), *UNRELATED], False, id="nearer-slice-freeze"),
        pytest.param([SLICED], [focus("slices/s"), freeze("plans/a"), *UNRELATED], True, id="nearer-slice-focus"),
        pytest.param([SLICED], [focus("phases/p"), freeze("lane:eng"), *UNRELATED], True, id="farther-lane-freeze"),
        pytest.param([{**SLICED, "kind": "ops"}], [focus("kind:ops"), *UNRELATED], True, id="kind-selector"),
        pytest.param([{**SLICED, "frozen": True}], [focus("phases/p"), *UNRELATED], False, id="explicit-frozen"),
        pytest.param(
            [MERGED, TARGET], [focus("plans/a"), freeze("slices/s"), *UNRELATED], False, id="merged-into-a-frozen-slice"
        ),
        pytest.param([MERGED], [focus("tasks/t5"), *UNRELATED], True, id="merged-into-a-task-the-ledger-lost"),
        pytest.param([OTHER, SLICED], [focus("phases/p"), *UNRELATED], True, id="second-task-focused"),
        pytest.param([OTHER], [focus("phases/p"), *UNRELATED], False, id="only-task-unfocused"),
        pytest.param([SLICED], UNRELATED, False, id="only-records-covering-no-task"),
    ],
)
def test_entitlement_holds_beside_records_covering_no_task(
    served: Served, tasks: list[dict[str, Any]], records: list[dict[str, str]], prioritized: bool
) -> None:
    served(tasks, records)
    assert entitled() is prioritized


@pytest.mark.feature("merge-priority-scoped-freeze-read")
@pytest.mark.parametrize(
    ("tasks", "task", "records", "kept"),
    [
        pytest.param(
            [{**SLICED, "kind": "ops"}, OTHER],
            "t9",
            [
                focus("plans/a"),
                focus("phases/q"),
                freeze("slices/s"),
                freeze("lane:eng"),
                focus("kind:ops"),
                *UNRELATED,
            ],
            [("focus", "plans/a"), ("freeze", "slices/s"), ("freeze", "lane:eng"), ("focus", "kind:ops")],
            id="chain-and-selectors",
        ),
        pytest.param(
            [MERGED, TARGET],
            "t9",
            [focus("tasks/t5"), freeze("slices/s"), focus("plans/a"), focus("tasks/t9"), *UNRELATED],
            [("focus", "tasks/t5"), ("freeze", "slices/s"), ("focus", "plans/a"), ("focus", "tasks/t9")],
            id="merged-into-chain",
        ),
        pytest.param([OTHER], "t8", [focus("phases/p"), *UNRELATED], [], id="nothing-covers-the-task"),
    ],
)
def test_the_freezes_read_for_a_task_answers_only_the_records_covering_it(
    served: Served,
    tasks: list[dict[str, Any]],
    task: str,
    records: list[dict[str, str]],
    kept: list[tuple[str, str]],
) -> None:
    requests = served(tasks, records)
    assert [(row["verb"], row["target"]) for row in covering(task)] == kept
    assert requests == [f"freezes?task={task}"]


@pytest.mark.feature("merge-priority-scoped-freeze-read")
def test_the_freezes_read_for_a_task_the_ledger_lacks_is_refused(served: Served) -> None:
    served([SLICED], [focus("plans/a")])
    with pytest.raises(HTTPError) as raised:
        covering("gone")
    assert raised.value.code == 404


def services_of(tmp_path: Path, tasks: list[dict[str, Any]], records: list[dict[str, str]]) -> Any:
    repository = store.SQLiteLedgerRepository(tmp_path / store.DATABASE)
    repository.import_document(SLUG, ledger_state(tasks, records, 0))
    return as_services(SimpleNamespace(repository=repository))


@pytest.mark.feature("merge-priority-scoped-freeze-read")
def test_the_route_answers_the_covering_records_with_their_revision(tmp_path: Path) -> None:
    services = services_of(tmp_path, [SLICED], [focus("plans/a"), freeze("lane:ci")])
    reply = routes.ledger_read(services, SLUG, "freezes", {"task": "t9"})
    assert [(row["verb"], row["target"]) for row in reply["data"]] == [("focus", "plans/a")]
    assert reply["revision"] == resources.revision(reply["data"])


@pytest.mark.feature("merge-priority-scoped-freeze-read")
def test_the_route_refuses_a_task_the_ledger_lacks_as_missing(tmp_path: Path) -> None:
    services = services_of(tmp_path, [SLICED], [focus("plans/a")])
    with pytest.raises(APIError) as refused:
        routes.ledger_read(services, SLUG, "freezes", {"task": "gone"})
    assert (refused.value.status, refused.value.code, str(refused.value)) == (404, "resource_missing", "No such task")


@pytest.mark.feature("merge-priority-scoped-freeze-read")
def test_a_plain_freezes_read_with_the_task_key_passes_the_gate(tmp_path: Path) -> None:
    services = services_of(tmp_path, [SLICED], [focus("plans/a"), freeze("lane:ci")])
    handler = SimpleNamespace(path=f"/api/v1/ledgers/{SLUG}/freezes?task=t9", headers={})
    reply = routes.ledger_get(handler, services, SLUG, "freezes")
    assert reply is not None
    assert [(row["verb"], row["target"]) for row in reply["data"]] == [("focus", "plans/a")]


@pytest.mark.feature("merge-priority-scoped-freeze-read")
def test_entitlement_reads_only_the_freezes_covering_each_task_naming_the_pull_request(served: Served) -> None:
    requests = served([OTHER, SLICED], [focus("phases/p"), *UNRELATED, *(freeze(f"tasks/f{n}") for n in range(150))])
    assert entitled() is True
    assert freeze_reads(requests) == ["freezes?task=t8", "freezes?task=t9"]


@pytest.mark.feature("merge-priority-scoped-freeze-read")
@pytest.mark.parametrize(
    ("code", "error"),
    [
        pytest.param(400, "revision_conflict", id="other-refusal"),
        pytest.param(404, "resource_missing", id="missing-task"),
        pytest.param(500, "schema_invalid", id="server-failure"),
    ],
)
def test_any_other_refusal_of_the_freezes_read_for_a_task_is_raised(
    monkeypatch: pytest.MonkeyPatch, code: int, error: str
) -> None:
    rows = [focus("plans/a"), freeze("tasks/t2")]
    reads: list[tuple[str, bool]] = []

    def resource(slug: str, path: str, collection: bool = False, **_: Any) -> list[dict[str, str]]:
        reads.append((path, collection))
        if not collection:
            raise refusal(path, code, error)
        return rows

    monkeypatch.setattr(ledger_client, "_ledger", lambda: SimpleNamespace(resource=resource))
    with pytest.raises(HTTPError) as raised:
        LedgerClient().freezes_covering(SLUG, "t9")
    assert raised.value.code == code
    assert reads == [("freezes?task=t9", False)]


@pytest.mark.feature("merge-priority-scoped-freeze-read")
def test_an_older_server_refusing_the_task_key_answers_from_the_whole_freezes_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    rows = [focus("plans/a"), freeze("tasks/t2")]
    reads: list[tuple[str, str, bool]] = []

    def resource(slug: str, path: str, collection: bool = False, **_: Any) -> list[dict[str, str]]:
        reads.append((slug, path, collection))
        if not collection:
            raise refusal(path, 400, "schema_invalid")
        return rows

    monkeypatch.setattr(ledger_client, "_ledger", lambda: SimpleNamespace(resource=resource))
    assert LedgerClient().freezes_covering(SLUG, "t9") == rows
    assert reads == [(SLUG, "freezes?task=t9", False), (SLUG, "freezes", True)]
