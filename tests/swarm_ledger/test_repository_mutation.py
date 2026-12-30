from types import SimpleNamespace

import pytest

from scripts.swarm_ledger import (
    ledger_alerts,
    ledger_artifacts,
    ledger_media,
    ledger_notifications,
    ledger_plans,
    ledger_priorities,
)
from scripts.swarm_ledger.repository import mutation


class Context:
    def __init__(self, meta, at, slug):
        self.at, self.rev, self.events, self.dirty, self.refused = at, meta["rev"] + 1, [], False, []
        self.slug = slug


def domain(calls, chat_kept=2, events_kept=2):
    def apply_changes(doc, changes, ctx):
        calls.append(("changes", doc, changes))
        ctx.dirty = "dirty" in changes
        ctx.refused.extend(change for change in changes if change.startswith("refuse"))
        return [change for change in changes if change.startswith("bad")]

    def gated(gate, doc, op, ctx):
        calls.append(("op", gate, doc, op["id"]))
        if op["id"].startswith("refused"):
            return False
        ctx.events.append(op["id"])
        return True

    return SimpleNamespace(
        Context=Context,
        now_ms=lambda: 50,
        earliest=lambda meta, at: calls.append(("earliest", dict(meta), at)) or 7,
        apply_changes=apply_changes,
        gated=gated,
        warnings=lambda doc: list(doc.get("big", [])),
        CHAT_KEPT=chat_kept,
        EVENTS_KEPT=events_kept,
        EVENTS_CEILING=events_kept * 5,
        EVENTS_WINDOW_MS=0,
    )


@pytest.fixture
def derived(monkeypatch):
    calls = []
    monkeypatch.setattr(ledger_artifacts, "sweep", lambda slug, doc, ctx: calls.append(("sweep", slug, doc, ctx.at)))
    monkeypatch.setattr(
        ledger_media, "attach_paths", lambda slug, doc, events: calls.append(("media", slug, doc, events))
    )
    monkeypatch.setattr(ledger_priorities, "derive", lambda doc, ctx: calls.append(("priorities", doc, ctx.at)))
    monkeypatch.setattr(ledger_notifications, "derive", lambda doc, ctx: calls.append(("notifications", doc, ctx.at)))
    monkeypatch.setattr(
        ledger_alerts, "derive", lambda doc, ctx, found, kept: calls.append(("alerts", doc, ctx, list(found), kept))
    )
    return calls


def test_apply_folds_changes_and_ops_in_order_and_records_the_change(derived):
    calls = []
    doc = {"chat": [1, 2, 3, 4, 5], "big": ["w1"]}
    meta = {"rev": 4, "events": [{"rev": 3}], "warnings": ["old"]}
    ops = [{"op": "stats_sync", "id": "s"}, {"op": "add", "id": "refused"}, {"op": "add", "id": "a"}]
    doc["_meta"] = meta
    rejected, ctx = mutation.apply("demo", doc, domain(calls), ["bad-1", "refuse-1"], ops, "G")
    assert rejected == ["bad-1", "refused"]
    assert calls == [
        ("earliest", {"rev": 4, "events": [{"rev": 3}], "warnings": ["old"], "members": {}}, 50),
        ("changes", doc, ["bad-1", "refuse-1"]),
        ("op", "G", doc, "refused"),
        ("op", "G", doc, "a"),
        ("op", "G", doc, "s"),
    ]
    assert derived == [
        ("sweep", "demo", doc, 50),
        ("media", "demo", doc, ["a", "s"]),
        ("priorities", doc, 50),
        ("notifications", doc, 50),
        ("alerts", doc, ctx, [(ledger_alerts.SIZE, "w1"), (ledger_alerts.SYNC, "refuse-1")], ["old"]),
    ]
    assert doc["chat"] == [4, 5]
    assert doc["_meta"] is meta
    assert ctx.changed is True
    assert ctx.slug == "demo"
    assert meta == {
        "rev": 5,
        "events": ["a", "s"],
        "events_trimmed": 3,
        "warnings": ["w1", "refuse-1"],
        "members": {},
        "created_at": 7,
        "updated_at": 50,
    }


def test_apply_hands_the_ops_and_every_rejected_id_to_the_plan_drop(derived, monkeypatch):
    seen = []
    monkeypatch.setattr(ledger_plans, "drop_refused", lambda *args: seen.append(args))
    doc = {"chat": [], "_meta": {"rev": 1, "events": [], "warnings": []}}
    ops = [{"op": "stats_sync", "id": "s"}, {"op": "add", "id": "refused"}]
    rejected, ctx = mutation.apply("demo", doc, domain([]), ["bad-1"], ops, None)
    assert seen == [(doc, [ops[1], ops[0]], ["bad-1", "refused"], ctx)]


def test_apply_without_anything_to_change_leaves_meta_alone(derived):
    meta = {"rev": 4, "events": ["e0"], "warnings": [], "members": {"m": {"role": "member"}}}
    doc = {"chat": []}
    doc["_meta"] = meta
    rejected, ctx = mutation.apply("demo", doc, domain([]))
    assert (rejected, ctx.changed) == ([], False)
    assert meta == {"rev": 4, "events": ["e0"], "warnings": [], "members": {"m": {"role": "member"}}, "created_at": 7}
    assert derived[-1] == ("alerts", doc, ctx, [], [])


@pytest.mark.parametrize(
    ("changes", "ops", "doc", "created"),
    [
        (["dirty"], None, {"chat": []}, False),
        (None, [{"op": "add", "id": "a"}], {"chat": []}, False),
        (None, None, {"chat": [], "big": ["w"]}, False),
        (None, None, {"chat": []}, True),
    ],
)
def test_each_kind_of_change_alone_moves_the_revision(derived, changes, ops, doc, created):
    meta = {"rev": 4, "events": [], "warnings": []}
    doc["_meta"] = meta
    _, ctx = mutation.apply("demo", doc, domain([]), changes, ops, created=created)
    assert (ctx.changed, meta["rev"], meta["updated_at"]) == (True, 5, 50)


class StampedContext(Context):
    def __init__(self, meta, at, slug):
        super().__init__(meta, at, slug)
        self.stamps, self.dropped = meta["stamps"], []


def batch_domain():
    core = domain([], events_kept=10)
    core.Context = StampedContext

    def gated(gate, doc, op, ctx):
        if op["id"] == "refused":
            ctx.refused.append("no p2")
            return False
        doc[op["id"]] = True
        doc["phases"].append(op["id"])
        doc["plans"]["c"]["phases"].append(op["id"])
        ctx.stamps[op["id"]] = 1
        ctx.events.append(op["id"])
        ctx.dropped.append(op["id"])
        ctx.dirty = True
        return True

    core.gated = gated
    return core


WARNING = ("sync", "no p2", "w-refused", "i-refused")
FIRST, PLAN, REFUSED = ({"op": "add", "id": "first"}, {"op": "plan_add", "id": "plan"}, {"op": "add", "id": "refused"})


@pytest.mark.parametrize(
    ("ops", "rejected", "applied", "raised"),
    [
        (
            [FIRST, PLAN, REFUSED],
            ["bad-1", "first", "plan", "refused"],
            [],
            [(["p0", "first", "plan"], [], 2, WARNING, []), (["p0"], [], 2, WARNING, [])],
        ),
        ([FIRST, REFUSED], ["bad-1", "refused"], ["first"], [(["p0", "first"], [], 2, WARNING, [])]),
        ([FIRST, PLAN], ["bad-1"], ["first", "plan"], []),
    ],
)
def test_a_batch_that_adds_a_plan_commits_every_op_or_none(derived, monkeypatch, ops, rejected, applied, raised):
    seen = []
    monkeypatch.setattr(ledger_alerts, "SYNC", "sync")
    monkeypatch.setattr(
        ledger_alerts,
        "raise_warning",
        lambda doc, ctx, warning, before: seen.append(
            (list(doc["phases"]), list(doc["alerts"]), ctx.rev, warning, before)
        ),
    )
    monkeypatch.setattr(ledger_alerts, "writer", lambda op, ctx: f"w-{op['id']}")
    monkeypatch.setattr(ledger_alerts, "item", lambda op: f"i-{op['id']}")
    core = batch_domain()
    real = core.apply_changes
    core.apply_changes = lambda doc, changes, ctx: (
        ctx.events.append("e0") or ctx.dropped.append("d0") or real(doc, changes, ctx)
    )
    meta = {"rev": 1, "events": [], "warnings": [], "stamps": {"old": 0}}
    doc = {"chat": [], "phases": ["p0"], "plans": {"c": {"phases": []}}, "_meta": meta}
    got, ctx = mutation.apply("demo", doc, core, ["bad-1", "dirty"], ops)
    assert got == rejected
    assert set(doc) == {"chat", "phases", "plans", "alerts", "_meta", *applied}
    assert (doc["phases"], doc["plans"]) == (["p0", *applied], {"c": {"phases": applied}})
    assert meta["stamps"] == {"old": 0, **dict.fromkeys(applied, 1)}
    assert (ctx.events, ctx.dropped, ctx.dirty) == (["e0", *applied], ["d0", *applied], True)
    assert seen == raised
