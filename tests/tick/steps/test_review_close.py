import json
from types import SimpleNamespace
from typing import Any, cast

import pytest

from scripts.events.bus import Bus, StateEntry, StateStore
from scripts.events.config import BusConfig
from scripts.events.memory import MemoryBus, open_bus
from scripts.hub import pulls
from scripts.review import record
from scripts.tick.adapters.coordination import StoreCoordination
from scripts.tick.adapters.fakes import FakeCoordination, fake_tools
from scripts.tick.deadline import Deadline
from scripts.tick.ports.contracts import UndeclaredEffect
from tests.review.fakes import store
from tests.tick.steps.test_review_queue import NOW, PULL, REPO, SLUG, Ledger, doc, publish, review, run

pytestmark = pytest.mark.unit


class BoundBus:
    def __init__(self, bus: MemoryBus) -> None:
        self.bus = bus

    def for_swarm(self, slug: str) -> Bus:
        return self.bus.for_swarm(slug)

    def state(self, bucket: str) -> StateStore:
        raise PermissionError("select a swarm before opening scoped state")


class ClosingLedger(Ledger):
    def __init__(self) -> None:
        super().__init__()
        self.writes: list[dict[str, Any]] = []

    def _call(self, slug: str, ops: list[dict[str, Any]]) -> dict[str, Any]:
        assert slug == SLUG
        self.writes.extend(ops)
        return {}


def task(short: str, data: dict[str, Any], **fields: Any) -> dict[str, Any]:
    row = review().review_task(short, data, doc())
    row["id"] = row.pop("task")
    return {**row, "state": "open", "claimed_by": "", **fields}


def scoped(ledger: ClosingLedger) -> set[str]:
    writes = [op for op in ledger.writes if op["op"] == "set"]
    assert all(op["value"] is True and op.get("status") for op in writes)
    assert all(op.get("if_state") == ["open"] and op.get("if_match") == {"claimed_by": ""} for op in writes)
    return {op["path"] for op in writes}


@pytest.mark.feature("swarm-review-close")
def test_opened_pull_still_queues_one_review() -> None:
    bus, ledger = open_bus(BusConfig()), ClosingLedger()
    publish(bus, "pull.opened", {"url": PULL})
    assert len(run(bus, ledger)) == 1
    assert len(ledger.added) == 1
    assert ledger.writes == []


@pytest.mark.feature("swarm-review-close")
@pytest.mark.parametrize("kind", ["pull.merged", "pull.closed"])
def test_terminal_pull_scopes_out_its_pull_and_merge_group_reviews(kind: str) -> None:
    bus, ledger, found = open_bus(BusConfig()), ClosingLedger(), store()
    pull = task("pr", {"url": PULL})
    group = task("mq", {"repository": REPO, "head": "head", "number": 7})
    record.remember_group(found, SLUG, record.Group(REPO, "head", "dev", 7))
    publish(bus, kind, {"url": PULL, "state": kind.split(".")[1], "head": "head", "queued": False})
    actions = run(bus, ledger, doc(pull, group), found)
    assert scoped(ledger) == {f"tasks/{pull['id']}/out_of_scope", f"tasks/{group['id']}/out_of_scope"}
    assert len(actions) == 2
    assert ledger.added == []
    assert run(bus, ledger, doc({**pull, "out_of_scope": True}, {**group, "out_of_scope": True}), found) == []


@pytest.mark.feature("swarm-review-close")
@pytest.mark.parametrize(
    "fields",
    [
        {"state": "claimed", "claimed_by": "reviewer"},
        {"claimed_by": "reviewer"},
        {"state": "done"},
        {"out_of_scope": True},
    ],
)
def test_terminal_pull_leaves_work_outside_open_unclaimed_reviews_unchanged(fields: dict[str, Any]) -> None:
    bus, ledger = open_bus(BusConfig()), ClosingLedger()
    own = task("pr", {"url": PULL}, **fields)
    other = task("pr", {"url": f"{REPO}/pull/8"})
    publish(bus, "pull.merged", {"url": PULL})
    assert run(bus, ledger, doc(own, other)) == []
    assert ledger.writes == []
    assert ledger.added == []


@pytest.mark.feature("swarm-review-close")
def test_terminal_pull_without_review_tasks_writes_nothing() -> None:
    bus, ledger = open_bus(BusConfig()), ClosingLedger()
    publish(bus, "pull.closed", {"url": PULL}, time=NOW)
    assert run(bus, ledger) == []
    assert ledger.writes == []
    assert ledger.added == []


@pytest.mark.feature("swarm-review-close")
def test_newer_release_scopes_out_older_reviews_of_its_repository_only() -> None:
    bus, ledger = open_bus(BusConfig()), ClosingLedger()
    old = task("rel", {"repository": REPO, "tag": "v1.0.0", "url": f"{REPO}/releases/tag/v1.0.0"})
    current = task("rel", {"repository": REPO, "tag": "v2.0.0", "url": f"{REPO}/releases/tag/v2.0.0"})
    newer = task("rel", {"repository": REPO, "tag": "v3.0.0", "url": f"{REPO}/releases/tag/v3.0.0"})
    foreign = task("rel", {"repository": f"{REPO}-other", "tag": "v1", "url": f"{REPO}-other/releases/tag/v1"})
    claimed = task(
        "rel",
        {"repository": REPO, "tag": "v0.9.0", "url": f"{REPO}/releases/tag/v0.9.0"},
        state="claimed",
        claimed_by="reviewer",
    )
    publish(bus, "release.published", {"repository": REPO, "tag": "v2.0.0", "url": f"{REPO}/releases/tag/v2.0.0"})
    assert len(run(bus, ledger, doc(old, current, newer, foreign, claimed))) == 2
    assert scoped(ledger) == {f"tasks/{old['id']}/out_of_scope", f"tasks/{current['id']}/out_of_scope"}
    assert ledger.added == []


@pytest.mark.feature("swarm-review-close")
def test_backfill_closes_only_terminal_tracked_pulls_and_groups() -> None:
    bus, ledger, found = open_bus(BusConfig()), ClosingLedger(), store()
    rows = [task("pr", {"url": f"{REPO}/pull/{number}"}) for number in (7, 8, 9, 10)]
    group = task("mq", {"repository": REPO, "head": "head", "number": 7})
    record.remember_group(found, SLUG, record.Group(REPO, "head", "dev", 7))
    claimed = task("pr", {"url": f"{REPO}/pull/11"}, claimed_by="reviewer")
    for number, state in ((7, "merged"), (8, "closed"), (9, "open"), (11, "merged")):
        url = f"{REPO}/pull/{number}"
        bus.state(pulls.BUCKET).create(pulls.key(url), json.dumps({"url": url, "state": state}).encode())
    assert len(run(bus, ledger, doc(*rows, group, claimed), found)) == 3
    assert scoped(ledger) == {f"tasks/{row['id']}/out_of_scope" for row in [*rows[:2], group]}
    assert ledger.added == []


@pytest.mark.feature("swarm-review-close")
def test_backfill_bounds_state_reads_and_writes_and_reaches_beyond_open_pulls(monkeypatch: pytest.MonkeyPatch) -> None:
    bus, found = open_bus(BusConfig()), store()
    monkeypatch.setattr(review(), "BATCH", 2)
    rows = sorted([task("pr", {"url": f"{REPO}/pull/{number}"}) for number in range(7, 12)], key=lambda row: row["id"])
    snapshots = bus.state(pulls.BUCKET)
    for index, row in enumerate(rows):
        url = row["description"].split()[4].removesuffix(".")
        snapshots.create(pulls.key(url), json.dumps({"url": url, "state": "open" if index < 2 else "merged"}).encode())
    reads: list[list[str]] = []
    original = snapshots.get_many

    def measured(keys: list[str]) -> list[StateEntry | None]:
        reads.append(keys)
        return original(keys)

    monkeypatch.setattr(snapshots, "get_many", measured)
    retired: set[str] = set()
    for index in range(4):
        ledger = ClosingLedger()
        state = doc(*[{**row, "out_of_scope": f"tasks/{row['id']}/out_of_scope" in retired} for row in rows])
        review().review_pass(bus, SLUG, state, ledger, NOW + index * 60_000, found)
        writes = scoped(ledger)
        assert len(writes) <= 2
        retired |= writes
    assert retired == {f"tasks/{row['id']}/out_of_scope" for row in rows[2:]}
    assert reads and all(len(keys) <= 2 for keys in reads)


@pytest.mark.feature("swarm-review-close")
def test_terminal_pull_matches_url_case_and_preserves_unresolved_or_foreign_groups() -> None:
    bus, ledger, found = open_bus(BusConfig()), ClosingLedger(), store()
    own = task("pr", {"url": PULL.upper()})
    foreign = task("mq", {"repository": f"{REPO}-other", "head": "shared", "number": 7})
    unknown = task("mq", {"repository": REPO, "head": "unknown", "number": 7})
    unlinked = task("mq", {"repository": REPO, "head": "unlinked", "number": None})
    record.remember_group(found, SLUG, record.Group(REPO, "shared", "dev", 7))
    record.remember_group(found, SLUG, record.Group(REPO, "unlinked", "dev", 0))
    publish(bus, "pull.merged", {"url": PULL})
    assert len(run(bus, ledger, doc(own, foreign, unknown, unlinked), found)) == 1
    assert scoped(ledger) == {f"tasks/{own['id']}/out_of_scope"}


@pytest.mark.feature("swarm-review-close")
@pytest.mark.parametrize(("previous", "current"), [("nightly", "v2"), ("v1", "nightly")])
def test_invalid_release_events_preserve_existing_reviews(previous: str, current: str) -> None:
    bus, ledger = open_bus(BusConfig()), ClosingLedger()
    old = task("rel", {"repository": REPO, "tag": previous, "url": f"{REPO}/releases/tag/{previous}"})
    event = {"repository": REPO, "tag": current, "url": f"{REPO}/releases/tag/{current}"}
    known = task("rel", event)
    publish(bus, "release.published", event)
    assert run(bus, ledger, doc(old, known)) == []
    assert ledger.writes == []


@pytest.mark.feature("swarm-review-close")
def test_two_release_events_in_one_pass_retire_the_earlier_generated_review() -> None:
    bus, ledger = open_bus(BusConfig()), ClosingLedger()
    first = {"repository": REPO, "tag": "v9", "url": f"{REPO}/releases/tag/v9"}
    second = {"repository": REPO, "tag": "v10", "url": f"{REPO}/releases/tag/v10"}
    publish(bus, "release.published", first)
    publish(bus, "release.published", second, time=NOW + 1)
    state = doc()
    assert len(run(bus, ledger, state)) == 3
    assert len(ledger.added) == 2
    assert scoped(ledger) == {f"tasks/{task('rel', first)['id']}/out_of_scope"}
    assert state == doc()


@pytest.mark.feature("swarm-review-close")
@pytest.mark.parametrize("delayed", [False, True])
@pytest.mark.parametrize("newer_state", ["claimed", "done"])
def test_older_release_arriving_after_newer_release_is_retired(delayed: bool, newer_state: str) -> None:
    bus, ledger = open_bus(BusConfig()), ClosingLedger()
    newer = {"repository": REPO, "tag": "v10", "url": f"{REPO}/releases/tag/v10"}
    older = {"repository": REPO, "tag": "v9", "url": f"{REPO}/releases/tag/v9"}
    publish(bus, "release.published", newer)
    state = doc()
    if delayed:
        assert len(run(bus, ledger, state)) == 1
        state = doc({**task("rel", newer), "state": newer_state, "claimed_by": "reviewer"})
    publish(bus, "release.published", older, time=NOW + 1)
    assert len(run(bus, ledger, state)) == (2 if delayed else 3)
    assert scoped(ledger) == {f"tasks/{task('rel', older)['id']}/out_of_scope"}


@pytest.mark.feature("swarm-review-close")
@pytest.mark.parametrize("active_step", [False, True])
def test_bound_bus_uses_the_authorized_global_hub_snapshot_reader(
    monkeypatch: pytest.MonkeyPatch, active_step: bool
) -> None:
    module, bus, ledger, found = review(), open_bus(BusConfig()), ClosingLedger(), store()
    snapshots = bus.state(pulls.BUCKET)
    snapshots.create(pulls.key(PULL), json.dumps({"state": "merged"}).encode())
    bound = cast(Bus, BoundBus(bus))
    own = task("pr", {"url": PULL})
    if active_step:
        monkeypatch.setattr(module, "_bus", lambda: bound)
        monkeypatch.setattr(module, "_hub_bus", lambda: bus)
        monkeypatch.setattr(found, "config", lambda slug: SimpleNamespace(state="running", max_review=1))
        values = {
            "store": found,
            "slug": SLUG,
            "doc": doc(own),
            "ledger": ledger,
            "tools": fake_tools(frozenset({"coordination"})),
            "deadline": Deadline.after(10),
        }
        actions = module._review_pass(SimpleNamespace(now_ms=lambda: NOW), values.__getitem__)
    else:
        state = module.ReviewState(snapshots, StoreCoordination(found, SLUG, "swarm"), Deadline.after(10))
        actions = module.review_pass(bound, SLUG, doc(own), ledger, NOW, found, state)
    assert len(actions) == 1
    assert scoped(ledger) == {f"tasks/{own['id']}/out_of_scope"}


@pytest.mark.feature("swarm-review-close")
def test_hub_reader_selects_authorized_unscoped_state_without_provisioning(monkeypatch: pytest.MonkeyPatch) -> None:
    module, bus = review(), open_bus(BusConfig())
    seen: list[BusConfig] = []
    config = BusConfig(backend="nats", scoped=True, provision=False)
    monkeypatch.setattr(module.BusConfig, "from_environ", lambda env: config)

    def opened(config: BusConfig) -> MemoryBus:
        seen.append(config)
        return bus

    monkeypatch.setattr(module, "open_bus", opened)
    assert module._hub_bus.__wrapped__() is bus
    assert len(seen) == 1 and not seen[0].scoped and not seen[0].provision


@pytest.mark.feature("swarm-review-close")
@pytest.mark.parametrize("expired", [False, True])
def test_review_cursor_requires_its_declared_effect_and_a_live_deadline(
    expired: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    module, bus, ledger, found = review(), open_bus(BusConfig()), ClosingLedger(), store()
    monkeypatch.setattr(module, "_bus", lambda: bus)
    monkeypatch.setattr(module, "_hub_bus", lambda: bus)
    monkeypatch.setattr(found, "config", lambda slug: SimpleNamespace(state="running", max_review=1))
    providers = fake_tools()
    assert isinstance(providers.coordination, FakeCoordination)
    tools = providers.for_effects(frozenset({"coordination"}) if expired else frozenset())
    values = {
        "store": found,
        "slug": SLUG,
        "doc": doc(task("pr", {"url": PULL})),
        "ledger": ledger,
        "tools": tools,
        "deadline": Deadline(0, lambda: 1) if expired else Deadline.after(10),
    }
    expected = TimeoutError if expired else UndeclaredEffect
    with pytest.raises(expected):
        module._review_pass(SimpleNamespace(now_ms=lambda: NOW), values.__getitem__)
    assert ledger.writes == []
    assert len(providers.coordination.calls) == (0 if expired else 1)
