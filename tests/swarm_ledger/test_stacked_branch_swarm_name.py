from collections.abc import Callable
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.handoff import envelope
from scripts.swarm import (
    apply_wait,
    bottleneck,
    capacity,
    claim_hold,
    dependency_branches,
    dispatcher,
    freeze,
    metrics,
    metrics_swarm,
    readiness,
    release_wait,
    stages,
)
from scripts.swarm.health import focus_check, focus_unclaimed, order_check, order_waiting, urgent_hold
from scripts.swarm_ledger import task_dependencies
from scripts.swarm_ledger.api import routes
from scripts.swarm_ledger.repository import hierarchy

pytestmark = pytest.mark.unit

CONFIG = SimpleNamespace(name="config")


class Stop(Exception):
    pass


@pytest.fixture
def published(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    seen: list[str] = []

    def record(dependency: dict[str, Any], task: dict[str, Any], slug: str) -> bool:
        seen.append(slug)
        return dependency["id"] == "dep" and task["id"] == "work"

    monkeypatch.setattr(dependency_branches, "published", record)
    return seen


@pytest.fixture
def configs(monkeypatch: pytest.MonkeyPatch) -> list[object]:
    fixes: list[object] = []

    def fix_phase(config: object) -> str:
        fixes.append(config)
        return "fx"

    monkeypatch.setattr(freeze, "fix_phase", fix_phase)
    return fixes


def ledger() -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]]:
    work = {
        "id": "work",
        "title": "Dependent work",
        "description": "word " * 40 + "\nProof: the stored outcome passes.",
        "lane": "eng",
        "kind": "code",
        "state": "open",
        "depends_on": ["dep"],
    }
    dependency = {"id": "dep", "state": "claimed", "kind": "code", "branch": "feature"}
    rows = {"work": work, "dep": dependency}
    return work, rows, {"tasks": [work, dependency], "phases": []}


def focus_verdict(doc: dict[str, Any], **named: str) -> str:
    found = focus_check.read(doc, "focus/lane:eng", "", 0, **named)
    assert isinstance(found, dict)
    return found["tasks"][0]["verdict"]


def focus_task_verdict(doc: dict[str, Any], **named: str) -> str:
    found = focus_check.task_rows(doc, "focus/lane:eng/tasks", "", **named)
    assert found is not None
    return found[0]["verdict"]


def store(slugs: list[str]) -> Any:
    def config(slug: str) -> object:
        slugs.append(slug)
        return CONFIG

    return SimpleNamespace(config=config)


LAYERS: dict[str, Callable[..., bool]] = {
    "dependencies": lambda work, rows, doc, **named: task_dependencies.ready(work, rows, **named),
    "claim guard": lambda work, rows, doc, **named: (
        not task_dependencies.held(
            work,
            {"by": "swarm", "fields": {"state": "claimed", "claimed_by": "engineer"}},
            list(rows.values()),
            **named,
        )
    ),
    "waits": lambda work, rows, doc, **named: claim_hold.waits(work, rows, **named) == "",
    "hold": lambda work, rows, doc, **named: claim_hold.hold(work, rows, doc, {}, "", **named) == "",
    "holds": lambda work, rows, doc, **named: not claim_hold.holds(work, rows, doc, {}, "", **named),
    "urgent": lambda work, rows, doc, **named: claim_hold.urgent(work, rows, doc, {}, "", **named) == "",
    "readiness": lambda work, rows, doc, **named: readiness.ready(work, rows, doc, {}, "", **named),
    "focus view": lambda work, rows, doc, **named: (
        focus_check.verdict(work, focus_check.view(doc, "", **named)) == focus_check.CLAIMABLE
    ),
    "focus read": lambda work, rows, doc, **named: focus_verdict(doc, **named) == focus_check.CLAIMABLE,
    "focus tasks": lambda work, rows, doc, **named: focus_task_verdict(doc, **named) == focus_check.CLAIMABLE,
    "stackable": lambda work, rows, doc, **named: task_dependencies.stackable(rows["dep"], work, **named),
    "stages": lambda work, rows, doc, **named: stages.claimable(doc, "", **named)(work),
    "stages claim": lambda work, rows, doc, **named: stages.Claim(doc, "", **named)(work),
}


@pytest.mark.feature("swarm-stacked-claim-real-branch")
@pytest.mark.parametrize("layer", list(LAYERS))
@pytest.mark.parametrize(("named", "expected"), [({"slug": "sw"}, "sw"), ({}, "")])
def test_each_readiness_layer_hands_its_swarm_name_to_the_branch_check(
    published: list[str], layer: str, named: dict[str, str], expected: str
) -> None:
    work, rows, doc = ledger()
    assert LAYERS[layer](work, rows, doc, **named)
    assert published == [expected]


@pytest.mark.feature("swarm-stacked-claim-real-branch")
@pytest.mark.parametrize(("named", "expected"), [({"slug": "sw"}, "sw"), ({}, "")])
def test_the_focus_view_keeps_its_fix_phase_and_swarm_name(named: dict[str, str], expected: str) -> None:
    seen = focus_check.view({"tasks": []}, "fx", **named)
    assert (seen.fix, seen.slug) == ("fx", expected)


@pytest.mark.feature("swarm-stacked-claim-real-branch")
@pytest.mark.parametrize(("named", "expected"), [({"slug": "sw"}, "sw"), ({}, "")])
def test_the_orders_read_views_the_ledger_under_its_swarm_name(
    monkeypatch: pytest.MonkeyPatch, named: dict[str, str], expected: str
) -> None:
    calls: list[tuple[Any, ...]] = []

    def view(*args: Any) -> None:
        calls.append(args)
        raise Stop

    doc: dict[str, Any] = {"tasks": []}
    monkeypatch.setattr(focus_check, "view", view)
    with pytest.raises(Stop):
        order_check.read(doc, "fx", **named)
    assert calls == [(doc, "fx", expected)]


@pytest.mark.feature("swarm-stacked-claim-real-branch")
def test_the_rank_pass_judges_each_undeferred_task_under_the_swarm_name(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[Any, ...]] = []

    def ready(task: dict[str, Any], *args: Any, **named: Any) -> bool:
        calls.append((task["id"], *args, named))
        return task["id"] != "unready"

    monkeypatch.setattr(readiness, "ready", ready)
    known = {name: {"id": name} for name in ("deferred", "kept", "unreleased", "unapplied", "unready")}
    doc, graph = {"tasks": list(known.values())}, {"node": {}}
    checks = (lambda task: task["id"] != "unreleased", lambda task: task["id"] != "unapplied")
    claimable = dispatcher._claimable(known, doc, graph, "fx", {"deferred"}, checks, "sw")  # pyright: ignore[reportPrivateUsage]
    assert claimable == {"kept"}
    assert sorted(call[0] for call in calls) == ["kept", "unapplied", "unready", "unreleased"]
    assert [call[1:] for call in calls] == [(known, doc, graph, "fx", {"slug": "sw"})] * 4


@pytest.mark.feature("swarm-stacked-claim-real-branch")
def test_the_rank_decision_hands_its_swarm_name_to_the_claimable_set(
    monkeypatch: pytest.MonkeyPatch, configs: list[object]
) -> None:
    calls: list[tuple[Any, ...]] = []

    def claimable(*args: Any) -> set[str]:
        calls.append(args)
        raise Stop

    def released(task: dict[str, Any]) -> bool:
        return True

    def applied(task: dict[str, Any]) -> bool:
        return True

    monkeypatch.setattr(dispatcher, "_claimable", claimable)
    monkeypatch.setattr(bottleneck, "read", lambda redis_store, slug: {})
    monkeypatch.setattr(release_wait, "checker", lambda config: released)
    monkeypatch.setattr(apply_wait, "checker", lambda config, known: applied)
    redis_store = SimpleNamespace(redis=SimpleNamespace(get=lambda key: None), key=lambda slug, name: name)
    doc: dict[str, Any] = {"tasks": [], "phases": []}
    with pytest.raises(Stop):
        dispatcher.rank_plan(dispatcher.rank_gather("sw", CONFIG, redis_store, doc, 0))
    assert configs == [CONFIG]
    assert calls == [({}, doc, hierarchy.project(doc)[0], "fx", set(), (released, applied), "sw")]


@pytest.mark.feature("swarm-stacked-claim-real-branch")
def test_the_metrics_pass_judges_claimable_work_under_the_swarm_name(
    monkeypatch: pytest.MonkeyPatch, configs: list[object]
) -> None:
    calls: list[tuple[Any, ...]] = []

    def claimable(*args: Any) -> None:
        calls.append(args)
        raise Stop

    watched: dict[str, Any] = {"tasks": []}
    seats = {"eng": 1}
    monkeypatch.setattr(metrics_swarm, "pull_rows", lambda *args: [])
    monkeypatch.setattr(freeze, "watched", lambda *args: watched)
    monkeypatch.setattr(metrics_swarm, "record_pass", lambda *args: None)
    monkeypatch.setattr(bottleneck, "record", lambda *args: None)
    monkeypatch.setattr(capacity, "read", lambda *args: {})
    monkeypatch.setattr(capacity, "caps", lambda *args: seats)
    monkeypatch.setattr(stages, "claimable", claimable)
    slugs: list[str] = []
    swarm = SimpleNamespace(store=store(slugs), ledger=None, doc={"tasks": []}, findings=[])
    with pytest.raises(Stop):
        metrics._collect("sw", 0, swarm, None, [], {})  # pyright: ignore[reportPrivateUsage, reportArgumentType]
    assert (slugs, configs) == (["sw"], [CONFIG])
    assert calls == [(watched, "fx", seats, "sw")]


@pytest.mark.feature("swarm-stacked-claim-real-branch")
def test_the_master_envelope_reads_open_orders_under_its_swarm_name(
    monkeypatch: pytest.MonkeyPatch, configs: list[object]
) -> None:
    reads: list[tuple[Any, ...]] = []
    state: dict[str, Any] = {"tasks": []}

    def orders(*args: Any) -> list[dict[str, str]]:
        reads.append(args)
        return [{"line": "an open order"}]

    monkeypatch.setattr(envelope, "orders_unread", lambda built, agent: {**built, "orders": []})
    monkeypatch.setattr(order_check, "read", orders)
    slugs: list[str] = []
    ledger = SimpleNamespace(state=lambda slug: state if slug == "sw" else None)
    found = envelope.with_orders({"ledger": "sw"}, store(slugs), ledger, None)  # pyright: ignore[reportArgumentType]
    assert found == {"ledger": "sw", "orders": ["an open order"]}
    assert (slugs, configs) == (["sw"], [CONFIG])
    assert reads == [(state, "fx", "sw")]


@pytest.mark.feature("swarm-stacked-claim-real-branch")
def test_the_orders_route_judges_orders_under_the_swarm_name(monkeypatch: pytest.MonkeyPatch) -> None:
    replies: list[tuple[Any, ...]] = []
    reads: list[tuple[Any, ...]] = []
    state: dict[str, Any] = {"tasks": []}

    def judged(services: object, slug: str, read: Callable[..., Any], listed: bool, too_large: str) -> Any:
        replies.append((services, slug, listed, too_large))
        return read(state, "fx")

    def orders(*args: Any) -> list[str]:
        reads.append(args)
        return ["order"]

    monkeypatch.setattr(routes, "judged_reply", judged)
    monkeypatch.setattr(order_check, "read", orders)
    services = SimpleNamespace()
    assert routes.orders_read(services, "sw") == ["order"]  # pyright: ignore[reportArgumentType]
    assert replies == [(services, "sw", True, routes.ORDERS_TOO_LARGE.format(slug="sw", target="<item>"))]
    assert reads == [(state, "fx", "sw")]


@pytest.mark.feature("swarm-stacked-claim-real-branch")
def test_the_urgent_hold_finding_judges_urgent_tasks_under_the_swarm_name(
    monkeypatch: pytest.MonkeyPatch, configs: list[object]
) -> None:
    calls: list[tuple[Any, ...]] = []

    def urgent(*args: Any) -> str:
        calls.append(args)
        raise Stop

    work, rows, doc = ledger()
    work["rank"] = "urgent"
    monkeypatch.setattr(urgent_hold, "read", lambda redis_store, slug: {})
    monkeypatch.setattr(release_wait, "checker", lambda config: lambda task: True)
    monkeypatch.setattr(claim_hold, "lab_reason", lambda redis_store, slug, fix: lambda task: "")
    monkeypatch.setattr(claim_hold, "urgent", urgent)
    slugs: list[str] = []
    with pytest.raises(Stop):
        urgent_hold.observe(store(slugs), "sw", doc, 0)
    assert (slugs, configs) == (["sw", "sw"], [CONFIG])
    assert calls == [(work, rows, doc, hierarchy.project(doc)[0], "fx", "sw")]


@pytest.mark.feature("swarm-stacked-claim-real-branch")
@pytest.mark.parametrize("finding", ["focus unclaimed", "order waiting"])
def test_the_focus_and_order_findings_read_the_ledger_under_the_swarm_name(
    monkeypatch: pytest.MonkeyPatch, configs: list[object], finding: str
) -> None:
    calls: list[tuple[Any, ...]] = []

    def judged(*args: Any) -> Any:
        calls.append(args)
        raise Stop

    doc: dict[str, Any] = {"tasks": []}
    slugs: list[str] = []
    if finding == "focus unclaimed":
        monkeypatch.setattr(focus_unclaimed, "read", lambda redis_store, slug: {})
        monkeypatch.setattr(focus_unclaimed, "full_lanes", lambda redis_store, slug: frozenset())
        monkeypatch.setattr(focus_check, "view", judged)
        observe = focus_unclaimed.observe
    else:
        monkeypatch.setattr(order_waiting, "read", lambda redis_store, slug: {})
        monkeypatch.setattr(order_check, "read", judged)
        observe = order_waiting.observe
    with pytest.raises(Stop):
        observe(store(slugs), "sw", doc, 0)
    assert (slugs, configs) == (["sw"], [CONFIG])
    assert calls == [(doc, "fx", "sw")]
