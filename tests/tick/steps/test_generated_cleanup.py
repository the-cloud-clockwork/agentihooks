"""The generated task cleanup scopes out open unclaimed work nobody waits for, in ledger order, fifty a pass."""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from importlib import import_module
from typing import Any, cast
from unittest.mock import Mock, call

import pytest

from scripts.swarm.ledger_client import LedgerRefused
from scripts.swarm_ledger import ledger_server
from scripts.swarm_ledger.api import schemas
from scripts.swarm_ledger.api.errors import APIError
from scripts.tick import registry
from scripts.tick.adapters.fakes import FakeLedger, fake_tools
from scripts.tick.adapters.ledger import ClientLedger
from scripts.tick.deadline import Deadline
from scripts.tick.steps import CallStep, actions_of, hook_domains

pytestmark = pytest.mark.unit

EFFECTS = frozenset({"ledger"})
UNPLANNED = "thin tasks no longer wait for a plan"
SOURCELESS = "the source task is out of scope"
SOURCE: dict[str, Any] = {"id": "t1", "state": "open", "lane": "eng", "phase": "p1", "description": "Fix the claim."}


@dataclass
class Accepting:
    """A ledger API client that grades every batch it is sent with the ledger API's own operation check."""

    sent: list[list[dict[str, Any]]] = field(default_factory=list[list[dict[str, Any]]])
    refused: list[str] = field(default_factory=list[str])

    def mutate(self, slug: str, operations: list[dict[str, Any]]) -> dict[str, Any]:
        self.sent.append(operations)
        try:
            schemas.check_operations(
                {"operation_id": slug, "ops": operations, "guards": {}}, ledger_server.core, ("t1",)
            )
        except APIError as error:
            self.refused.append(str(error))
            return {"rejected": ["refused"]}
        return {}


@dataclass
class Pass:
    lines: list[str]
    ledger: FakeLedger

    def calls(self) -> list[tuple[str, tuple[object, ...]]]:
        return [(call.operation, call.args) for call in self.ledger.calls]


def _step() -> CallStep:
    import_module("scripts.tick.steps.generated")
    found = {step.name: step for step in registry.steps()}["generated task cleanup"]
    assert isinstance(found, CallStep)
    return found


def _run(tasks: list[dict[str, Any]], ledger: FakeLedger | None = None, deadline: Deadline | None = None) -> Pass:
    held = ledger or FakeLedger({})
    values: dict[str, Any] = {
        "doc": {"tasks": tasks},
        "tools": replace(fake_tools(), ledger=held).for_effects(EFFECTS),
        "deadline": deadline or Deadline.after(5),
    }
    run: Callable[[Any, Callable[[str], Any]], Any] = _step().call
    return Pass(run(None, values.__getitem__), held)


def _plan(tid: str = "enhance-t1", **fields: Any) -> dict[str, Any]:
    return {"id": tid, "state": "open", "lane": "plan", "kind": "plan", "enhances": "t1", "phase": "p1", **fields}


def _documentation(tid: str = "doc-t1", **fields: Any) -> dict[str, Any]:
    generated = {"profile": "documentation", "follow_up": True, "depends_on": ["t1"]}
    return {"id": tid, "state": "open", "lane": "eng", "kind": "code", **generated, **fields}


def _scoped(tid: str, reason: str) -> dict[str, object]:
    return {
        "op": "set",
        "id": f"generated-close-{tid}",
        "by": "swarm",
        "path": f"tasks/{tid}/out_of_scope",
        "value": True,
        "status": reason,
    }


@pytest.mark.feature("tick-generated-task-cleanup")
def test_the_step_reads_the_ledger_and_writes_only_the_ledger() -> None:
    step = _step()
    assert (step.group, step.lane, step.interval_s, step.floor_s, step.feature, step.effects) == (
        "wrapper phases",
        "tick",
        120.0,
        2.0,
        "tick-generated-task-cleanup",
        EFFECTS,
    )
    assert (step.needs, step.reads, step.writes) == (frozenset(), hook_domains("doc"), {actions_of(step.name)})


@pytest.mark.feature("tick-generated-task-cleanup")
@pytest.mark.parametrize("target", [{}, {"state": "done"}, {"state": "claimed"}, {"out_of_scope": True}, None])
def test_an_open_plan_of_a_thin_task_is_scoped_out_whatever_its_target_reads(target: dict[str, Any] | None) -> None:
    found = _run([*([] if target is None else [{**SOURCE, **target}]), _plan()])
    assert found.calls() == [("mutate", ([_scoped("enhance-t1", UNPLANNED)],))]
    assert found.lines == [f"scoped out enhance-t1: {UNPLANNED}"]


@pytest.mark.feature("tick-generated-task-cleanup")
def test_a_phase_plan_and_a_thin_task_stay_as_they_are() -> None:
    thin = {**SOURCE, "enhancement": "needed"}
    assert _run([thin, _plan("plan-p1", enhances="")]).calls() == []


@pytest.mark.feature("tick-generated-task-cleanup")
def test_an_abandoned_source_scopes_out_its_documentation() -> None:
    found = _run([{**SOURCE, "state": "blocked", "out_of_scope": True}, _documentation()])
    assert found.calls() == [("mutate", ([_scoped("doc-t1", SOURCELESS)],))]
    assert found.lines == [f"scoped out doc-t1: {SOURCELESS}"]


@pytest.mark.feature("tick-generated-task-cleanup")
@pytest.mark.parametrize("state", ["done", "open", "blocked", "claimed", "missing"])
def test_documentation_for_an_in_scope_or_missing_source_stays_open(state: str) -> None:
    source = [] if state == "missing" else [{**SOURCE, "state": state}]
    assert _run([*source, _documentation()]).calls() == []


@pytest.mark.feature("tick-generated-task-cleanup")
@pytest.mark.parametrize("child", [_plan, _documentation])
@pytest.mark.parametrize(
    "fields",
    [
        {"state": "claimed"},
        {"claimed_by": "planner"},
        {"state": "done"},
        {"state": "blocked"},
        {"out_of_scope": True},
        {"state": None},
    ],
    ids=["claimed state", "claimed owner", "done", "blocked", "already scoped", "missing state"],
)
def test_generated_tasks_that_are_not_open_and_unclaimed_stay(
    child: Callable[..., dict[str, Any]], fields: dict[str, Any]
) -> None:
    source = {**SOURCE, "state": "done", "out_of_scope": True}
    found = _run([source, child(**fields)])
    assert (found.lines, found.calls()) == ([], [])


@pytest.mark.feature("tick-generated-task-cleanup")
@pytest.mark.parametrize(
    "fields",
    [{"profile": "engineer"}, {"follow_up": False}, {"depends_on": []}, {"depends_on": ["t1", "t2"]}],
    ids=["other profile", "requested documentation", "no source", "multiple sources"],
)
def test_only_generated_documentation_with_one_source_is_scoped_out(fields: dict[str, Any]) -> None:
    source = {**SOURCE, "state": "blocked", "out_of_scope": True}
    assert _run([source, _documentation(**fields)]).calls() == []
    undated = {key: value for key, value in _documentation().items() if key != "depends_on"}
    assert _run([source, undated]).calls() == []


@pytest.mark.feature("tick-generated-task-cleanup")
def test_a_pass_scopes_out_at_most_fifty_in_ledger_order() -> None:
    source = {**SOURCE, "state": "done", "out_of_scope": True}
    children = [_documentation(f"doc-{n}") if n % 2 else _plan(f"enhance-{n}") for n in range(51)]
    found = _run([source, *children])
    expected = [_scoped(child["id"], SOURCELESS if n % 2 else UNPLANNED) for n, child in enumerate(children[:50])]
    assert found.calls() == [("mutate", ([operation],)) for operation in expected]
    assert len(found.lines) == 50


@pytest.mark.feature("tick-generated-task-cleanup")
def test_a_pass_stops_when_its_deadline_expires_and_writes_nothing_on_a_spent_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert _run([_plan()], deadline=Deadline.after(0)).calls() == []
    now = [0.0]
    ledger = FakeLedger({})
    mutate = ledger.mutate

    def expire_after_write(operations: Sequence[Mapping[str, object]], *, deadline: Deadline) -> object:
        result = mutate(operations, deadline=deadline)
        now[0] = 1.0
        return result

    monkeypatch.setattr(ledger, "mutate", expire_after_write)
    found = _run([_plan("enhance-t1"), _plan("enhance-t2")], ledger, Deadline(1.0, lambda: now[0]))
    assert found.calls() == [("mutate", ([_scoped("enhance-t1", UNPLANNED)],))]


@pytest.mark.feature("tick-generated-task-cleanup")
def test_a_refused_write_is_reported_and_the_next_one_is_still_sent(monkeypatch: pytest.MonkeyPatch) -> None:
    ledger = FakeLedger({})
    writer = Mock(side_effect=[LedgerRefused("cleanup refused"), {}])
    monkeypatch.setattr(ledger, "mutate", writer)
    deadline = Deadline.after(5)
    found = _run([_plan("enhance-t1"), _plan("enhance-t2")], ledger, deadline)
    assert writer.call_args_list == [
        call([_scoped(f"enhance-{tid}", UNPLANNED)], deadline=deadline) for tid in ("t1", "t2")
    ]
    assert found.lines == ["refused cleanup of enhance-t1: cleanup refused", f"scoped out enhance-t2: {UNPLANNED}"]


@pytest.mark.feature("tick-generated-task-cleanup")
def test_the_ledger_api_accepts_every_write() -> None:
    client = Accepting()
    ledger = cast(FakeLedger, ClientLedger("sw", lambda remaining: cast(Any, client)))
    _run([{**SOURCE, "state": "done", "out_of_scope": True}, _plan(), _documentation()], ledger)
    assert client.refused == []
    assert client.sent == [[_scoped("enhance-t1", UNPLANNED)], [_scoped("doc-t1", SOURCELESS)]]
