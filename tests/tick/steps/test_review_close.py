import json
import subprocess
from collections.abc import Mapping
from functools import partial
from types import SimpleNamespace
from typing import Any, cast

import pytest

from scripts.events.bus import Bus, StateEntry, StateStore
from scripts.events.config import BusConfig
from scripts.events.memory import MemoryBus, open_bus
from scripts.hub import pulls
from scripts.review import record
from scripts.swarm import github_reads
from scripts.swarm.ledger_client import LedgerRefused
from scripts.tick.adapters.coordination import StoreCoordination
from scripts.tick.adapters.fakes import FakeCoordination, FakeSourceControl, fake_tools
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
        for operation in ops:
            assert operation["by"] == "swarm"
            assert isinstance(operation["id"], str) and operation["id"]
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
    assert {operation["status"] for operation in ledger.writes} == {"The pull request has merged or closed."}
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
@pytest.mark.parametrize("repository", [REPO, "https://github.com/releases/tag"], ids=["ordinary", "release-delimiter"])
def test_newer_release_scopes_out_older_reviews_of_its_repository_only(repository: str) -> None:
    bus, ledger = open_bus(BusConfig()), ClosingLedger()
    old = task("rel", {"repository": repository, "tag": "v1.0.0", "url": f"{repository}/releases/tag/v1.0.0"})
    current = task("rel", {"repository": repository, "tag": "v2.0.0", "url": f"{repository}/releases/tag/v2.0.0"})
    newer = task("rel", {"repository": repository, "tag": "v3.0.0", "url": f"{repository}/releases/tag/v3.0.0"})
    foreign = task(
        "rel", {"repository": f"{repository}-other", "tag": "v1", "url": f"{repository}-other/releases/tag/v1"}
    )
    claimed = task(
        "rel",
        {"repository": repository, "tag": "v0.9.0", "url": f"{repository}/releases/tag/v0.9.0"},
        state="claimed",
        claimed_by="reviewer",
    )
    publish(
        bus,
        "release.published",
        {"repository": repository, "tag": "v2.0.0", "url": f"{repository}/releases/tag/v2.0.0"},
    )
    assert len(run(bus, ledger, doc(old, current, newer, foreign, claimed))) == 2
    assert scoped(ledger) == {f"tasks/{old['id']}/out_of_scope", f"tasks/{current['id']}/out_of_scope"}
    assert {operation["status"] for operation in ledger.writes} == {"A newer release supersedes this review."}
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
    assert {operation["status"] for operation in ledger.writes} == {"The tracked pull request has merged or closed."}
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
def test_terminal_pull_closes_url_case_and_title_named_reviews_and_keeps_foreign_or_unlinked_groups() -> None:
    bus, ledger, found = open_bus(BusConfig()), ClosingLedger(), store()
    own = task("pr", {"url": PULL.upper()})
    foreign = task("mq", {"repository": f"{REPO}-other", "head": "shared", "number": 7})
    unknown = task("mq", {"repository": REPO, "head": "unknown", "number": 7})
    unlinked = task("mq", {"repository": REPO, "head": "unlinked", "number": None})
    record.remember_group(found, SLUG, record.Group(REPO, "shared", "dev", 7))
    record.remember_group(found, SLUG, record.Group(REPO, "unlinked", "dev", 0))
    publish(bus, "pull.merged", {"url": PULL})
    assert len(run(bus, ledger, doc(own, foreign, unknown, unlinked), found)) == 2
    assert scoped(ledger) == {f"tasks/{own['id']}/out_of_scope", f"tasks/{unknown['id']}/out_of_scope"}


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
def test_a_zero_review_cap_closes_a_stale_review_and_queues_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    module, bus, ledger, found = review(), open_bus(BusConfig()), ClosingLedger(), store()
    bus.state(pulls.BUCKET).create(pulls.key(PULL), json.dumps({"state": "merged"}).encode())
    publish(bus, "pull.opened", {"url": f"{REPO}/pull/9"}, f"{REPO}/pull/9")
    monkeypatch.setattr(module, "_bus", lambda: bus)
    monkeypatch.setattr(module, "_hub_bus", lambda: bus)
    monkeypatch.setattr(found, "config", lambda slug: SimpleNamespace(state="running", max_review=0))
    own = task("pr", {"url": PULL})
    values = {
        "store": found,
        "slug": SLUG,
        "doc": doc(own),
        "ledger": ledger,
        "tools": fake_tools(frozenset({"coordination"})),
        "deadline": Deadline.after(10),
    }
    module._review_pass(SimpleNamespace(now_ms=lambda: NOW), values.__getitem__)
    assert scoped(ledger) == {f"tasks/{own['id']}/out_of_scope"}
    assert ledger.added == []


@pytest.mark.feature("swarm-review-close")
def test_hub_reader_selects_authorized_unscoped_state_without_provisioning(monkeypatch: pytest.MonkeyPatch) -> None:
    module, bus = review(), open_bus(BusConfig())
    seen: list[BusConfig] = []
    monkeypatch.setenv("AGENTIHOOKS_BUS", "nats")
    monkeypatch.setenv("AGENTIHOOKS_BUS_SCOPED", "1")
    monkeypatch.setenv("AGENTIHOOKS_BUS_BIND", "1")

    def opened(config: BusConfig) -> MemoryBus:
        seen.append(config)
        return bus

    monkeypatch.setattr(module, "open_bus", opened)
    assert module._hub_bus.__wrapped__() is bus
    assert len(seen) == 1
    assert seen[0].backend == "nats" and seen[0].scoped is False and seen[0].provision is False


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


@pytest.mark.feature("swarm-review-close")
def test_terminal_events_keep_all_actions_and_write_each_review_once(monkeypatch: pytest.MonkeyPatch) -> None:
    bus, ledger, found = open_bus(BusConfig()), ClosingLedger(), store()
    urls = [PULL, f"{REPO}/pull/8"]
    rows = [task("pr", {"url": url}) for url in urls]
    reads: list[list[str]] = []
    snapshots = bus.state(pulls.BUCKET)

    def measured(keys: list[str]) -> list[StateEntry | None]:
        reads.append(keys)
        return [None for _ in keys]

    monkeypatch.setattr(snapshots, "get_many", measured)
    for url in urls:
        publish(bus, "pull.merged", {"url": url}, key=url)
    publish(bus, "pull.closed", {"url": PULL}, key=PULL, time=NOW + 1)
    actions = run(bus, ledger, doc(*rows), found)
    assert len(actions) == len(ledger.writes) == 2
    assert scoped(ledger) == {f"tasks/{row['id']}/out_of_scope" for row in rows}
    assert reads == []


@pytest.mark.feature("swarm-review-close")
def test_refused_review_closure_reports_the_task_on_stderr(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    bus, ledger = open_bus(BusConfig()), ClosingLedger()
    own = task("pr", {"url": PULL})

    def refused(slug: str, ops: list[dict[str, Any]]) -> dict[str, Any]:
        raise LedgerRefused("held")

    monkeypatch.setattr(ledger, "_call", refused)
    publish(bus, "pull.merged", {"url": PULL})
    assert run(bus, ledger, doc(own)) == []
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err == f"review pass: the ledger refused {own['id']}: held\n"
    assert ledger.writes == []


@pytest.mark.feature("swarm-review-close")
@pytest.mark.parametrize("repository", [REPO, "https://github.com/releases/tag"])
@pytest.mark.parametrize("latest_state", ["open", "claimed", "done"])
def test_refused_release_cleanup_retries_without_another_event(
    monkeypatch: pytest.MonkeyPatch, repository: str, latest_state: str
) -> None:
    bus, ledger = open_bus(BusConfig()), ClosingLedger()
    event = {"repository": repository, "tag": "v2.0.0", "url": f"{repository}/releases/tag/v2.0.0"}
    old = task("rel", {**event, "tag": "v1.0.0", "url": f"{repository}/releases/tag/v1.0.0"})
    current = task("rel", event, state=latest_state, claimed_by="reviewer" if latest_state == "claimed" else "")
    claimed = task("rel", {**event, "tag": "v0.9.0", "url": f"{repository}/releases/tag/v0.9.0"}, claimed_by="reviewer")
    state = doc(old, current, claimed)
    original = ledger._call

    def refused(slug: str, ops: list[dict[str, Any]]) -> dict[str, Any]:
        raise LedgerRefused("held")

    monkeypatch.setattr(ledger, "_call", refused)
    publish(bus, "release.published", event)
    assert run(bus, ledger, state) == []
    assert ledger.writes == []
    monkeypatch.setattr(ledger, "_call", original)
    assert run(bus, ledger, state) == [f"scoped out {old['id']}: A newer release supersedes this review."]
    assert scoped(ledger) == {f"tasks/{old['id']}/out_of_scope"}
    assert ledger.added == []


@pytest.mark.feature("swarm-review-close")
def test_release_and_pull_backfill_share_the_batch_cap(monkeypatch: pytest.MonkeyPatch) -> None:
    bus, found = open_bus(BusConfig()), store()
    monkeypatch.setattr(review(), "BATCH", 2)
    old = [
        task("rel", {"repository": REPO, "tag": f"v{number}", "url": f"{REPO}/releases/tag/v{number}"})
        for number in range(1, 5)
    ]
    latest = task("rel", {"repository": REPO, "tag": "v5", "url": f"{REPO}/releases/tag/v5"}, state="done")
    foreign = task("rel", {"repository": f"{REPO}-other", "tag": "v1", "url": f"{REPO}-other/releases/tag/v1"})
    invalid = task("rel", {"repository": REPO, "tag": "nightly", "url": f"{REPO}/releases/tag/nightly"})
    claimed = task("rel", {"repository": REPO, "tag": "v0", "url": f"{REPO}/releases/tag/v0"}, claimed_by="reviewer")
    pull = task("pr", {"url": PULL})
    rows = [invalid, *old, latest, foreign, claimed, pull]
    bus.state(pulls.BUCKET).create(pulls.key(PULL), json.dumps({"url": PULL, "state": "merged"}).encode())
    retired: set[str] = set()
    for _ in range(4):
        ledger = ClosingLedger()
        state = doc(*[{**row, "out_of_scope": f"tasks/{row['id']}/out_of_scope" in retired} for row in rows])
        assert len(run(bus, ledger, state, found)) <= 2
        writes = scoped(ledger)
        assert len(writes) <= 2
        retired |= writes
    assert retired == {f"tasks/{row['id']}/out_of_scope" for row in [*old, pull]}


@pytest.mark.feature("swarm-review-close")
@pytest.mark.parametrize("repository", [REPO, "https://github.com/releases/tag"])
def test_release_event_retires_reviews_beyond_the_backfill_cap(
    monkeypatch: pytest.MonkeyPatch, repository: str
) -> None:
    bus, ledger = open_bus(BusConfig()), ClosingLedger()
    monkeypatch.setattr(review(), "BATCH", 1)
    old = [
        task("rel", {"repository": repository, "tag": f"v{number}", "url": f"{repository}/releases/tag/v{number}"})
        for number in (1, 2)
    ]
    event = {"repository": repository, "tag": "v3", "url": f"{repository}/releases/tag/v3"}
    latest = task("rel", event)
    publish(bus, "release.published", event)
    assert len(run(bus, ledger, doc(*old, latest))) == 2
    assert scoped(ledger) == {f"tasks/{row['id']}/out_of_scope" for row in old}
    assert ledger.added == []


@pytest.mark.feature("swarm-review-close")
@pytest.mark.parametrize("terminal", ["merged", "closed"])
def test_backfill_continues_after_an_open_pull_in_the_same_batch(terminal: str) -> None:
    bus, ledger = open_bus(BusConfig()), ClosingLedger()
    rows = sorted([task("pr", {"url": f"{REPO}/pull/{number}"}) for number in (7, 8)], key=lambda row: row["id"])
    for index, row in enumerate(rows):
        url = row["description"].split()[4].removesuffix(".")
        bus.state(pulls.BUCKET).create(
            pulls.key(url), json.dumps({"url": url, "state": "open" if index == 0 else terminal}).encode()
        )
    assert run(bus, ledger, doc(*rows)) == [
        f"scoped out {rows[1]['id']}: The tracked pull request has merged or closed."
    ]
    assert scoped(ledger) == {f"tasks/{rows[1]['id']}/out_of_scope"}


@pytest.mark.feature("swarm-review-close")
def test_release_backfill_preserves_distinct_repository_keys() -> None:
    bus, ledger = open_bus(BusConfig()), ClosingLedger()
    old = task(
        "rel",
        {
            "repository": "https://github.com/team/straße",
            "tag": "v1",
            "url": "https://github.com/team/straße/releases/tag/v1",
        },
    )
    foreign = task(
        "rel",
        {
            "repository": "https://github.com/team/strasse",
            "tag": "v2",
            "url": "https://github.com/team/strasse/releases/tag/v2",
        },
    )
    assert run(bus, ledger, doc(old, foreign)) == []
    assert ledger.writes == []


@pytest.mark.feature("swarm-review-close")
def test_group_records_resolve_once_per_review_pass(monkeypatch: pytest.MonkeyPatch) -> None:
    bus, ledger, found = open_bus(BusConfig()), ClosingLedger(), store()
    heads = ["first", "second", "missing"]
    rows = [task("mq", {"repository": REPO, "head": head, "number": 7}) for head in heads]
    foreign = task("mq", {"repository": f"{REPO}-other", "head": heads[0], "number": 7})
    for head, number in zip(heads[:2], (7, 11), strict=True):
        record.remember_group(found, SLUG, record.Group(REPO, head, "dev", number))
    calls: list[str] = []
    original = record.groups_of

    def measured(found: Any, slug: str, heads: list[str]) -> dict[str, record.Group | None]:
        calls.extend(heads)
        return original(found, slug, heads)

    monkeypatch.setattr(record, "groups_of", measured)
    for kind, number in (("pull.merged", 8), ("pull.closed", 9), ("pull.merged", 10)):
        publish(bus, kind, {"url": f"{REPO}/pull/{number}"})
    assert run(bus, ledger, doc(*rows, foreign), found) == []
    assert calls == heads
    assert ledger.writes == []


@pytest.mark.feature("swarm-review-close")
@pytest.mark.parametrize("initial", [None, 8])
def test_group_resolution_refreshes_between_passes_with_reused_state(initial: int | None) -> None:
    bus, ledger, found = open_bus(BusConfig()), ClosingLedger(), store()
    own = task("mq", {"repository": REPO, "head": "changing", "number": initial})
    if initial is not None:
        record.remember_group(found, SLUG, record.Group(REPO, "changing", "dev", initial))
    state = review().ReviewState(bus.state(pulls.BUCKET), FakeCoordination(), Deadline.after(60))
    publish(bus, "pull.merged", {"url": PULL})
    assert review().review_pass(bus, SLUG, doc(own), ledger, NOW, found, state) == []
    record.remember_group(found, SLUG, record.Group(REPO, "changing", "dev", 7))
    state.snapshots.create(pulls.key(PULL), json.dumps({"url": PULL, "state": "merged"}).encode())
    assert review().review_pass(bus, SLUG, doc(own), ledger, NOW, found, state) == [
        f"scoped out {own['id']}: The tracked pull request has merged or closed."
    ]
    assert scoped(ledger) == {f"tasks/{own['id']}/out_of_scope"}


@pytest.mark.feature("swarm-review-close")
def test_unresolved_review_links_do_not_read_hub_snapshots(monkeypatch: pytest.MonkeyPatch) -> None:
    module, bus, ledger, found = review(), open_bus(BusConfig()), ClosingLedger(), store()
    rows = [
        {"id": "review-pr-missing", "lane": "review", "state": "open"},
        {"id": "review-pr-plain", "lane": "review", "state": "open", "description": "No link recorded."},
        task("mq", {"repository": REPO, "head": "unknown", "number": None}),
    ]
    reads: list[list[str]] = []

    def measured(keys: list[str]) -> list[StateEntry | None]:
        reads.append(keys)
        return [None for _ in keys]

    monkeypatch.setattr(bus.state(pulls.BUCKET), "get_many", measured)
    assert module._link(rows[0]) == module._link(rows[1]) == ""
    assert module._pull_of(rows[2], partial(record.group_of, partial(record.group_of, found, SLUG))) == ""
    assert run(bus, ledger, doc(*rows), found) == []
    assert reads == []


@pytest.mark.feature("swarm-review-close")
def test_merge_group_identity_requires_its_kind_and_complete_commit_url() -> None:
    module, found = review(), store()
    record.remember_group(found, SLUG, record.Group(REPO, "head", "dev", 7))
    unrelated = {"id": "review-other-head", "description": f"Review {REPO}/commit/head."}
    assert module._pull_of(unrelated, partial(record.group_of, found, SLUG)) == ""
    assert module._pull_of({"id": "review-mq-head", "description": f"Review {REPO}/tree/head."}, partial(record.group_of, found, SLUG)) == ""
    titled = task("mq", {"repository": REPO, "head": "head", "number": 7})
    for head in ("", "head/extra"):
        invalid = {**titled, "description": f"Review {REPO}/commit/{head}."}
        assert module._pull_of(invalid, partial(record.group_of, found, SLUG)) == ""



@pytest.mark.feature("swarm-review-close")
def test_merge_group_repository_can_contain_the_commit_segment() -> None:
    module, found = review(), store()
    repository = "https://github.com/owner/commit"
    record.remember_group(found, SLUG, record.Group(repository, "head", "dev", 7))
    own = task("mq", {"repository": repository, "head": "head", "number": 7})
    assert module._pull_of(own, partial(record.group_of, partial(record.group_of, found, SLUG))) == f"{repository}/pull/7"


@pytest.mark.feature("swarm-review-close")
def test_backfill_cursor_advances_after_an_open_pull(monkeypatch: pytest.MonkeyPatch) -> None:
    module, bus, found = review(), open_bus(BusConfig()), store()
    monkeypatch.setattr(module, "BATCH", 1)
    rows = sorted([task("pr", {"url": f"{REPO}/pull/{number}"}) for number in (7, 8)], key=lambda row: row["id"])
    for index, row in enumerate(rows):
        url = module._pull_of(row, partial(record.group_of, partial(record.group_of, found, SLUG)))
        bus.state(pulls.BUCKET).create(
            pulls.key(url), json.dumps({"state": "open" if index == 0 else "merged"}).encode()
        )
    first, second = ClosingLedger(), ClosingLedger()
    assert run(bus, first, doc(*rows), found) == []
    assert len(run(bus, second, doc(*rows), found)) == 1
    assert scoped(second) == {f"tasks/{rows[1]['id']}/out_of_scope"}


@pytest.mark.feature("swarm-review-close")
def test_backfill_fallback_deadline_limits_cursor_writes(monkeypatch: pytest.MonkeyPatch) -> None:
    module, bus, ledger, found = review(), open_bus(BusConfig()), ClosingLedger(), store()
    elapsed = [0.0]
    original = found.redis.get

    def deadline(seconds: float) -> Deadline:
        return Deadline.after(seconds, clock=lambda: elapsed[0])

    def delayed(key: str) -> Any:
        value = original(key)
        elapsed[0] = 60.5
        return value

    monkeypatch.setattr(module, "Deadline", SimpleNamespace(after=deadline))
    monkeypatch.setattr(found.redis, "get", delayed)
    with pytest.raises(TimeoutError, match="tool deadline expired"):
        run(bus, ledger, doc(task("pr", {"url": PULL})), found)
    assert ledger.writes == []


UNTRACKED = "The pull request has merged or closed."
ONE_PULL = "query($u0: URI!) { p0: resource(url: $u0) { ... on PullRequest { state } } }"
TWO_PULLS = (
    "query($u0: URI!, $u1: URI!) { p0: resource(url: $u0) { ... on PullRequest { state } } "
    "p1: resource(url: $u1) { ... on PullRequest { state } } }"
)
PARTIAL = json.dumps(
    {"data": {"p0": {"state": "MERGED"}, "p1": None}, "errors": [{"path": ["p1"], "type": "NOT_FOUND"}]}
)


class Refusing:
    def __init__(self, error: BaseException) -> None:
        self.error = error
        self.asked: list[tuple[str, Mapping[str, str]]] = []
        self.held: list[tuple[str, Deadline]] = []

    def graph(self, document: str, variables: Mapping[str, str], *, deadline: Deadline) -> Any:
        self.asked.append((document, variables))
        raise self.error

    def backing_off(self, *, deadline: Deadline) -> bool:
        return False

    def hold(self, endpoint: str, *, deadline: Deadline) -> None:
        self.held.append((endpoint, deadline))


class RefusedHold(Refusing):
    def __init__(self, error: BaseException, refusal: BaseException) -> None:
        super().__init__(error)
        self.refusal = refusal

    def hold(self, endpoint: str, *, deadline: Deadline) -> None:
        super().hold(endpoint, deadline=deadline)
        raise self.refusal


def untracked_group(found: Any, number: int) -> dict[str, Any]:
    head = f"head{number}"
    record.remember_group(found, SLUG, record.Group(REPO, head, "dev", number))
    return task("mq", {"repository": REPO, "head": head, "number": number})


def graphs(source: FakeSourceControl) -> list[tuple[object, ...]]:
    return [call.args for call in source.calls if call.operation == "graph"]


def backfill(
    bus: MemoryBus,
    ledger: ClosingLedger,
    found: Any,
    source: Any,
    *rows: dict[str, Any],
    deadline: Deadline | None = None,
) -> list[str]:
    module = review()
    coordination = StoreCoordination(found, SLUG, "swarm")
    state = module.ReviewState(bus.state(pulls.BUCKET), coordination, deadline or Deadline.after(60), source)
    return module.review_pass(bus, SLUG, doc(*rows), ledger, NOW, found, state)


def by_id(*rows: dict[str, Any]) -> list[dict[str, Any]]:
    return sorted(rows, key=lambda row: row["id"])


@pytest.mark.feature("swarm-review-close")
@pytest.mark.parametrize("github", ["MERGED", "CLOSED"])
def test_step_closes_merge_group_reviews_of_pulls_the_hub_does_not_track(
    github: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    module, bus, ledger, found = review(), open_bus(BusConfig()), ClosingLedger(), store()
    monkeypatch.setattr(module, "_bus", lambda: bus)
    monkeypatch.setattr(module, "_hub_bus", lambda: bus)
    monkeypatch.setattr(found, "config", lambda slug: SimpleNamespace(state="running", max_review=1))
    group = untracked_group(found, 17)
    providers = fake_tools()
    source = cast(FakeSourceControl, providers.source_control)
    source.answers["graph"] = {"data": {"p0": {"state": github}}}
    values = {
        "store": found,
        "slug": SLUG,
        "doc": doc(group),
        "ledger": ledger,
        "tools": providers.for_effects(frozenset({"coordination", "source_control"})),
        "deadline": Deadline.after(10),
    }
    actions = module._review_pass(SimpleNamespace(now_ms=lambda: NOW), values.__getitem__)
    assert actions == [f"scoped out {group['id']}: {UNTRACKED}"]
    assert scoped(ledger) == {f"tasks/{group['id']}/out_of_scope"}
    assert graphs(source) == [(ONE_PULL, {"u0": f"{REPO}/pull/17"})]


@pytest.mark.feature("swarm-review-close")
def test_backfill_asks_github_only_for_merge_group_pulls_without_hub_state() -> None:
    bus, ledger, found = open_bus(BusConfig()), ClosingLedger(), store()
    untracked, tracked = untracked_group(found, 17), untracked_group(found, 18)
    pull = task("pr", {"url": f"{REPO}/pull/19"})
    url = f"{REPO}/pull/18"
    bus.state(pulls.BUCKET).create(pulls.key(url), json.dumps({"url": url, "state": "open"}).encode())
    source = FakeSourceControl({"graph": {"data": {"p0": {"state": "OPEN"}}}})
    assert backfill(bus, ledger, found, source, untracked, tracked, pull) == []
    assert ledger.writes == []
    assert graphs(source) == [(ONE_PULL, {"u0": f"{REPO}/pull/17"})]


@pytest.mark.feature("swarm-review-close")
def test_backfill_without_untracked_merge_group_pulls_asks_github_nothing() -> None:
    bus, ledger, found = open_bus(BusConfig()), ClosingLedger(), store()
    tracked, pull = untracked_group(found, 18), task("pr", {"url": f"{REPO}/pull/19"})
    url = f"{REPO}/pull/18"
    bus.state(pulls.BUCKET).create(pulls.key(url), json.dumps({"url": url, "state": "merged"}).encode())
    source = FakeSourceControl()
    actions = backfill(bus, ledger, found, source, tracked, pull)
    assert actions == [f"scoped out {tracked['id']}: The tracked pull request has merged or closed."]
    assert graphs(source) == []


@pytest.mark.feature("swarm-review-close")
def test_backfill_asks_github_for_at_most_ten_untracked_pulls_in_one_document() -> None:
    bus, ledger, found = open_bus(BusConfig()), ClosingLedger(), store()
    rows = {number: untracked_group(found, number) for number in range(20, 31)}
    source = FakeSourceControl({"graph": {"data": {f"p{index}": {"state": "MERGED"} for index in range(11)}}})
    assert len(backfill(bus, ledger, found, source, *rows.values())) == 10
    [(document, variables)] = graphs(source)
    assert variables == {f"u{index}": f"{REPO}/pull/{number}" for index, number in enumerate(range(20, 30))}
    assert cast(str, document).count("resource(url:") == 10
    assert scoped(ledger) == {f"tasks/{rows[number]['id']}/out_of_scope" for number in range(20, 30)}


@pytest.mark.feature("swarm-review-close")
def test_open_untracked_pulls_rotate_through_the_ten_pull_cap_across_passes() -> None:
    bus, found = open_bus(BusConfig()), store()
    rows = [untracked_group(found, number) for number in range(20, 31)]
    source = FakeSourceControl({"graph": {"data": {f"p{index}": {"state": "OPEN"} for index in range(10)}}})
    for _ in range(3):
        assert backfill(bus, ClosingLedger(), found, source, *rows) == []
    asked = [list(cast(Mapping[str, str], variables).values()) for _, variables in graphs(source)]
    first = [f"{REPO}/pull/{number}" for number in range(20, 30)]
    assert asked == [first, [f"{REPO}/pull/30"], first]


@pytest.mark.feature("swarm-review-close")
def test_github_cursor_reaches_every_pull_across_multiple_backfill_windows() -> None:
    bus, found, ledger = open_bus(BusConfig()), store(), ClosingLedger()
    numbers = [*range(1000, 1050), *range(2000, 2050)]
    rows = [{**untracked_group(found, number), "id": f"review-mq-{index:03d}"} for index, number in enumerate(numbers)]
    source = FakeSourceControl({"graph": {"data": {f"p{index}": {"state": "OPEN"} for index in range(10)}}})
    for _ in range(10):
        assert backfill(bus, ledger, found, source, *rows) == []
    asked = [set(cast(Mapping[str, str], variables).values()) for _, variables in graphs(source)]
    assert all(len(batch) <= 10 for batch in asked)
    assert set().union(*asked) == {f"{REPO}/pull/{number}" for number in numbers}
    source.answers["graph"] = {"data": {f"p{index}": {"state": "MERGED"} for index in range(10)}}
    for _ in range(10):
        backfill(bus, ledger, found, source, *rows)
    assert scoped(ledger) == {f"tasks/{row['id']}/out_of_scope" for row in rows}


def cursor_keys(found: Any) -> list[str]:
    return sorted(found.redis.scan_iter(match="*review-github*"))


@pytest.mark.feature("swarm-review-close")
def test_github_cursor_keeps_rotating_when_a_window_head_closes_and_stays_one_bounded_key() -> None:
    bus, found = open_bus(BusConfig()), store()
    numbers = [*range(1000, 1050), *range(2000, 2025)]
    rows = [{**untracked_group(found, number), "id": f"review-mq-{index:03d}"} for index, number in enumerate(numbers)]
    source = FakeSourceControl({"graph": {"data": {f"p{index}": {"state": "OPEN"} for index in range(10)}}})
    for _ in range(3):
        assert backfill(bus, ClosingLedger(), found, source, *rows) == []
    assert backfill(bus, ClosingLedger(), found, source, *rows[1:50], *rows[51:]) == []
    asked = [list(cast(Mapping[str, str], variables).values()) for _, variables in graphs(source)]
    assert asked[1] == [f"{REPO}/pull/{number}" for number in range(2000, 2010)]
    assert asked[3] == [f"{REPO}/pull/{number}" for number in range(2010, 2020)]
    [key] = cursor_keys(found)
    assert json.loads(found.redis.get(key)) == {"0": f"{REPO}/pull/1019", "1": f"{REPO}/pull/2019"}
    assert backfill(bus, ClosingLedger(), found, source, *rows[:10]) == []
    assert cursor_keys(found) == [key]
    assert json.loads(found.redis.get(key)) == {"0": f"{REPO}/pull/1009"}


@pytest.mark.feature("swarm-review-close")
def test_a_backfill_batch_starting_twenty_five_reviews_in_shares_the_first_windows_github_cursor() -> None:
    bus, found = open_bus(BusConfig()), store()
    numbers = [*range(3000, 3025), *range(2000, 2050)]
    rows = [{**untracked_group(found, number), "id": f"review-mq-{index:03d}"} for index, number in enumerate(numbers)]
    source = FakeSourceControl({"graph": {"data": {f"p{index}": {"state": "OPEN"} for index in range(10)}}})
    assert backfill(bus, ClosingLedger(), found, source, *rows[:25]) == []
    for _ in range(2):
        assert backfill(bus, ClosingLedger(), found, source, *rows) == []
    asked = [list(cast(Mapping[str, str], variables).values()) for _, variables in graphs(source)]
    assert asked == [
        [f"{REPO}/pull/{number}" for number in range(3000, 3010)],
        [f"{REPO}/pull/{number}" for number in range(2000, 2010)],
        [f"{REPO}/pull/{number}" for number in range(2010, 2020)],
    ]


@pytest.mark.feature("swarm-review-close")
def test_last_backfill_window_keeps_its_github_cursor_when_the_review_count_rounds_down() -> None:
    bus, found = open_bus(BusConfig()), store()
    rows = [{**untracked_group(found, 1000 + index), "id": f"review-mq-{index:03d}"} for index in range(125)]
    source = FakeSourceControl({"graph": {"data": {f"p{index}": {"state": "OPEN"} for index in range(10)}}})
    for _ in range(6):
        assert backfill(bus, ClosingLedger(), found, source, *rows) == []
    asked = [list(cast(Mapping[str, str], variables).values()) for _, variables in graphs(source)]
    assert asked == [
        [f"{REPO}/pull/{number}" for number in range(first, first + 10)]
        for first in (1000, 1050, 1100, 1010, 1060, 1110)
    ]


@pytest.mark.feature("swarm-review-close")
def test_backfill_reads_nothing_from_github_and_keeps_its_cursor_during_a_backoff() -> None:
    bus, ledger, found = open_bus(BusConfig()), ClosingLedger(), store()
    source = FakeSourceControl({"backing_off": True, "graph": {"data": {"p0": {"state": "MERGED"}}}})
    assert backfill(bus, ledger, found, source, untracked_group(found, 17)) == []
    assert [call.operation for call in source.calls] == ["backing_off"]
    assert ledger.writes == []
    assert cursor_keys(found) == []


@pytest.mark.feature("swarm-review-close")
def test_rate_limited_github_read_holds_the_graphql_backoff_under_the_step_deadline_and_closes_nothing() -> None:
    bus, ledger, found = open_bus(BusConfig()), ClosingLedger(), store()
    answer = json.dumps({"data": {"p0": {"state": "MERGED"}}})
    source = Refusing(subprocess.CalledProcessError(1, ["gh"], output=answer, stderr="API rate limit exceeded"))
    deadline = Deadline.after(60)
    assert backfill(bus, ledger, found, source, untracked_group(found, 17), deadline=deadline) == []
    assert source.held == [("graphql", deadline)]
    assert ledger.writes == []
    assert source.asked == [(ONE_PULL, {"u0": f"{REPO}/pull/17"})]


@pytest.mark.feature("swarm-review-close")
@pytest.mark.parametrize(
    "refusal",
    [
        TimeoutError("tool deadline expired"),
        subprocess.SubprocessError("hold refused"),
        ValueError("hold refused"),
        KeyError("hold refused"),
        TypeError("hold refused"),
    ],
)
def test_a_refused_rate_limit_hold_keeps_the_batch_cleanup(refusal: BaseException) -> None:
    bus, ledger, found = open_bus(BusConfig()), ClosingLedger(), store()
    first, second = untracked_group(found, 17), untracked_group(found, 18)
    hub, url = task("pr", {"url": f"{REPO}/pull/19"}), f"{REPO}/pull/19"
    bus.state(pulls.BUCKET).create(pulls.key(url), json.dumps({"url": url, "state": "merged"}).encode())
    limited = subprocess.CalledProcessError(1, ["gh"], output=PARTIAL, stderr="API rate limit exceeded")
    source = RefusedHold(limited, refusal)
    actions = backfill(bus, ledger, found, source, *by_id(first, second, hub))
    assert f"scoped out {hub['id']}: The tracked pull request has merged or closed." in actions
    assert scoped(ledger) == {f"tasks/{hub['id']}/out_of_scope"}
    assert [endpoint for endpoint, _ in source.held] == ["graphql"]


class Timed:
    def __init__(self) -> None:
        self.seen: list[tuple[str, float]] = []

    def graph(self, document: str, variables: Mapping[str, str], *, deadline: Deadline) -> Any:
        self.seen.append((github_reads.CALLER.get(), deadline.remaining))
        return {"data": {"p0": {"state": "OPEN"}}}

    def backing_off(self, *, deadline: Deadline) -> bool:
        return False


@pytest.mark.feature("swarm-review-close")
@pytest.mark.parametrize(("step", "bound"), [(600.0, 20.0), (5.0, 5.0)])
def test_github_read_names_its_caller_and_waits_at_most_twenty_seconds(step: float, bound: float) -> None:
    bus, ledger, found = open_bus(BusConfig()), ClosingLedger(), store()
    source = Timed()
    deadline = Deadline.after(step, clock=lambda: 0.0)
    assert backfill(bus, ledger, found, source, untracked_group(found, 17), deadline=deadline) == []
    assert source.seen == [("tick.review.untracked", bound)]
    assert github_reads.CALLER.get() == "swarm.rest"


@pytest.mark.feature("swarm-review-close")
@pytest.mark.parametrize(
    ("error", "closes"),
    [
        (subprocess.CalledProcessError(1, ["gh"], output=PARTIAL), True),
        (subprocess.CalledProcessError(1, ["gh"], output="not json"), False),
        (subprocess.CalledProcessError(1, ["gh"]), False),
        (TimeoutError("tool deadline expired"), False),
        (subprocess.TimeoutExpired(["gh"], 1), False),
        (OSError("gh is missing"), False),
        (ValueError("Expecting value: line 1 column 1 (char 0)"), False),
    ],
)
def test_refused_github_reads_close_only_what_their_body_shows_and_keep_the_pass(
    error: BaseException, closes: bool
) -> None:
    bus, ledger, found = open_bus(BusConfig()), ClosingLedger(), store()
    first, second = untracked_group(found, 17), untracked_group(found, 18)
    hub, url = task("pr", {"url": f"{REPO}/pull/19"}), f"{REPO}/pull/19"
    bus.state(pulls.BUCKET).create(pulls.key(url), json.dumps({"url": url, "state": "merged"}).encode())
    source = Refusing(error)
    actions = backfill(bus, ledger, found, source, *by_id(first, second, hub))
    assert f"scoped out {hub['id']}: The tracked pull request has merged or closed." in actions
    closed = {f"tasks/{first['id']}/out_of_scope"} if closes else set()
    assert scoped(ledger) == {f"tasks/{hub['id']}/out_of_scope", *closed}
    assert source.asked == [(TWO_PULLS, {"u0": f"{REPO}/pull/17", "u1": f"{REPO}/pull/18"})]


@pytest.mark.feature("swarm-review-close")
@pytest.mark.parametrize(
    "body",
    [None, [], {}, {"data": None}, {"data": {"p0": None}}, {"data": {"p0": {"state": "OPEN"}}}, {"data": {"p1": {}}}],
)
def test_github_bodies_without_a_terminal_state_close_nothing(body: object) -> None:
    bus, ledger, found = open_bus(BusConfig()), ClosingLedger(), store()
    source = FakeSourceControl({"graph": body})
    assert backfill(bus, ledger, found, source, untracked_group(found, 17)) == []
    assert ledger.writes == []
    assert len(graphs(source)) == 1


@pytest.mark.feature("swarm-review-close")
def test_merge_group_reviews_without_a_group_record_resolve_the_pull_their_title_names() -> None:
    module, found = review(), store()
    titled = task("mq", {"repository": REPO, "head": "gone", "number": 17})
    other = {**titled, "title": "Review the merge queue group for pull request 17 of gadgets"}
    unnumbered = task("mq", {"repository": REPO, "head": "gone", "number": None})
    untitled = dict(titled)
    del untitled["title"]
    record.remember_group(found, SLUG, record.Group(REPO, "kept", "dev", 0))
    kept = task("mq", {"repository": REPO, "head": "kept", "number": 18})
    assert module._pull_of(titled, partial(record.group_of, found, SLUG)) == f"{REPO}/pull/17"
    for title in (titled["title"].lower(), titled["title"].upper()):
        assert module._pull_of({**titled, "title": title}, partial(record.group_of, found, SLUG)) == f"{REPO}/pull/17"
    assert module._pull_of(titled, partial(record.group_of, found, SLUG), from_title=False) == ""
    assert module._pull_of(untitled, partial(record.group_of, found, SLUG)) == ""
    assert module._pull_of(other, partial(record.group_of, found, SLUG)) == module._pull_of(unnumbered, partial(record.group_of, found, SLUG)) == ""
    assert module._pull_of(kept, partial(record.group_of, found, SLUG)) == ""


@pytest.mark.feature("swarm-review-close")
def test_backfill_closes_a_merge_group_review_without_a_group_record_whose_pull_merged() -> None:
    bus, ledger, found = open_bus(BusConfig()), ClosingLedger(), store()
    gone = task("mq", {"repository": REPO, "head": "gone", "number": 17})
    source = FakeSourceControl({"graph": {"data": {"p0": {"state": "MERGED"}}}})
    assert backfill(bus, ledger, found, source, gone) == [f"scoped out {gone['id']}: {UNTRACKED}"]
    assert graphs(source) == [(ONE_PULL, {"u0": f"{REPO}/pull/17"})]


@pytest.mark.feature("swarm-review-close")
def test_backfill_queries_both_scheme_casings_in_its_first_window() -> None:
    bus, ledger, found = open_bus(BusConfig()), ClosingLedger(), store()
    upper = REPO.replace("https://", "HTTPS://", 1)
    rows = [
        task("mq", {"repository": upper, "head": "upper", "number": 17}),
        task("mq", {"repository": REPO, "head": "lower", "number": 18}),
    ]
    source = FakeSourceControl({"graph": {"data": {"p0": {"state": "MERGED"}, "p1": {"state": "CLOSED"}}}})
    assert set(backfill(bus, ledger, found, source, *rows)) == {f"scoped out {row['id']}: {UNTRACKED}" for row in rows}
    assert graphs(source) == [(TWO_PULLS, {"u0": f"{upper}/pull/17", "u1": f"{REPO}/pull/18"})]


@pytest.mark.feature("swarm-review-close")
def test_expired_records_of_distinct_open_pulls_do_not_supersede_each_other() -> None:
    bus, ledger, found = open_bus(BusConfig()), ClosingLedger(), store()
    rows = [task("mq", {"repository": REPO, "head": f"gone{number}", "number": number}) for number in (17, 18)]
    source = FakeSourceControl({"graph": {"data": {"p0": {"state": "OPEN"}, "p1": {"state": "OPEN"}}}})
    assert backfill(bus, ledger, found, source, *rows) == []
    assert graphs(source) == [(TWO_PULLS, {"u0": f"{REPO}/pull/17", "u1": f"{REPO}/pull/18"})]


@pytest.mark.feature("swarm-review-close")
def test_incomplete_commit_links_preserve_titled_reviews_without_graph_reads() -> None:
    bus, ledger, found = open_bus(BusConfig()), ClosingLedger(), store()
    rows = [
        {
            **task("mq", {"repository": REPO, "head": f"gone{index}", "number": 17 + index}),
            "description": f"Review {REPO}/commit/{head}.",
        }
        for index, head in enumerate(("", "gone/extra"))
    ]
    source = FakeSourceControl({"graph": {"data": {"p0": {"state": "MERGED"}, "p1": {"state": "MERGED"}}}})
    assert backfill(bus, ledger, found, source, *rows) == []
    assert graphs(source) == []
