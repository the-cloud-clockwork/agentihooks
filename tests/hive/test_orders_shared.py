"""What two pods of one hive share besides agents: task folders, master logins and the starts placed on the hive."""

import json
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest

from scripts.hive import daemon, headroom, parts, pod_identity, pod_room, registry
from scripts.hive.orders import ACK_MARGIN_MS, Ack, Consumer, Orders
from scripts.master_claude_login import ROUTE
from scripts.swarm import commands, overrun
from scripts.swarm.store import AgentRecord, RedisStore, SwarmConfig
from scripts.swarm_ledger import ledger_workspace
from tests.helpers.hive_pods import Pods
from tests.hive.test_orders import setup as setup
from tests.hive.test_starts import claimer, place
from tests.hive.test_starts import hub as hub

pytestmark = pytest.mark.unit
HIVE, SLUG = "host", "fixture"


@pytest.fixture
def pods(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> SimpleNamespace:
    """Two pods with a home each; ``sync`` publishes the folders of the pod it names."""
    from tests.store_double import StoreDouble

    redis: Any = StoreDouble()
    store: Any = RedisStore(redis)
    store.create(SwarmConfig(SLUG, ".", 1, 0))
    hive = Pods(monkeypatch, redis, HIVE, redis.time()[0] * 1000)
    monkeypatch.setattr(Path, "home", lambda: tmp_path / hive.acting)
    found = SimpleNamespace(hive=hive, redis=redis, store=store, runs={"pod-0": set[str](), "pod-1": set[str]()})

    def find(name: str) -> Any:
        return SimpleNamespace(ok=True, value=name if name in found.runs[hive.acting] else None)

    def sync(pod: str) -> None:
        hive.acting = pod
        Consumer(redis, HIVE, Mock(find=find)).sync_workspaces(45)

    found.sync = sync
    return found


def wrote(pods: SimpleNamespace, pod: str, task: str, text: str) -> None:
    pods.hive.acting = pod
    folder = ledger_workspace.folder(SLUG, task)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "progress.md").write_text(text, encoding="utf-8")


def works(pods: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, *agents: tuple[str, str]) -> None:
    listed = [
        AgentRecord(f"eng-{task}", "eng", task, execution_id=f"run-{task}", hive=HIVE, member=member, started_at=1)
        for task, member in agents
    ]
    monkeypatch.setattr(pods.store.__class__, "agents", lambda self, slug: listed)


def files(pods: SimpleNamespace, task: str) -> dict[str, str]:
    return json.loads(pods.redis.get(ledger_workspace.task_files_key(HIVE, SLUG, task)) or "{}")


@pytest.mark.feature("hive-pod-parts")
@pytest.mark.parametrize(("switch", "kept"), [("true", "new step\n"), ("false", "old step\n")])
def test_a_stale_folder_on_the_sibling_never_replaces_the_copy_of_the_pod_that_runs_the_task(
    pods: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, switch: str, kept: str
) -> None:
    monkeypatch.setenv(pod_identity.SETTING, switch)
    works(pods, monkeypatch, ("one", "pod-0"))
    wrote(pods, "pod-1", "one", "old step\n")
    wrote(pods, "pod-0", "one", "new step\n")

    pods.sync("pod-0")
    pods.sync("pod-1")

    assert files(pods, "one") == {"progress.md": kept}


@pytest.mark.feature("hive-pod-parts")
def test_the_progress_lines_of_both_pods_reach_the_page_and_the_tick(
    pods: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    works(pods, monkeypatch, ("one", "pod-0"), ("two", "pod-1"), ("old", ""))
    pods.runs["pod-1"].add("eng-old")
    for pod, task in (("pod-0", "one"), ("pod-1", "two"), ("pod-1", "old"), ("pod-0", "old")):
        wrote(pods, pod, task, f"{task} on {pod}\n")
    pods.sync("pod-0")
    pods.sync("pod-1")
    pods.sync("pod-0")
    pods.hive.acting = "controller"
    monkeypatch.setattr(commands, "hive_id", lambda: "controller")
    tasks = [{"id": task, "workspace": "~/folder"} for task in ("one", "two", "old")]

    lines = ledger_workspace.published(pods.store, SLUG, {"tasks": tasks})
    commands.publish(pods.store, SLUG, {}, lines)

    expected = {"one": "one on pod-0", "two": "two on pod-1", "old": "old on pod-1"}
    assert {task: copy["latest_progress"] for task, copy in lines.items()} == expected
    assert commands.workspaces(pods.store, SLUG) == lines
    mail: Any = SimpleNamespace(store=pods.store, slug=SLUG, doc={"tasks": tasks})
    assert "two on pod-1" in str(overrun._steps(mail, "two"))


def login(account: str, slot: int = 1) -> dict[str, Any]:
    return {"harness": "claude", "account": account, "slot": slot, "week_left": 90.0}


@pytest.mark.feature("hive-pod-parts")
def test_login_rows_carry_their_pod_and_a_dead_pods_rows_go(pods: SimpleNamespace) -> None:
    hive = pods.hive

    def beat(pod: str, *rows: dict[str, Any]) -> list[dict[str, Any]]:
        hive.acting = pod
        merged = daemon._pod_logins(pods.redis, HIVE, list(rows))
        registry.beat(pods.redis, HIVE, {"heartbeat_at": hive.now, "master_logins": merged})
        return merged

    beat("pod-0", login("a"), login("b", 2))
    expected = [
        {**login("a"), "member": "pod-0"},
        {**login("c"), "member": "pod-1"},
        {**login("b", 2), "member": "pod-0"},
    ]
    assert beat("pod-1", login("c")) == expected
    assert beat("pod-0", login("a"), login("b", 2)) == expected

    hive.lose("pod-1")
    assert beat("pod-1", login("c")) == [{**login("c"), "member": "pod-1"}]


@pytest.mark.feature("hive-pod-parts")
def test_login_rows_name_no_pod_with_the_switch_off(pods: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(pod_identity.SETTING, "false")
    rows = [login("a")]

    assert daemon._pod_logins(pods.redis, HIVE, rows) is rows


def room(hive: Pods, pod: str, free: int) -> None:
    measured = {"cpus": 8, "load5": 0.0, "available_mb": free, "total_mb": 16_000, "measured_at": hive.now}
    hive.redis.set(parts.key(headroom.key(HIVE), pod), json.dumps(measured))


@pytest.fixture
def ordered(setup: SimpleNamespace, monkeypatch: pytest.MonkeyPatch) -> SimpleNamespace:
    """A start both pods read once it is placed, with pod-0 acting and no room on it."""
    setup.hive = Pods(monkeypatch, setup.redis, HIVE, setup.redis.time()[0] * 1000)
    room(setup.hive, "pod-0", 0)
    room(setup.hive, "pod-1", 15_000)
    return setup


def claims(ordered: SimpleNamespace, hub: Any) -> None:
    """The acting pod looks for placed starts once and launches in this process what it claims."""

    def begin(start: Any) -> Any:
        ordered.consumer.begin(start)
        return SimpleNamespace(poll=lambda: 0)

    claimer(ordered, hub, begin, ordered.hive.acting).claim_placed()


@pytest.mark.feature("hive-pod-parts")
def test_a_pod_without_room_leaves_the_order_to_its_sibling_that_has_it(ordered: SimpleNamespace, hub: Any) -> None:
    start = place(ordered)

    claims(ordered, hub)
    assert not ordered.runtime.spawn.called
    assert ordered.orders.ack(start) is None

    ordered.hive.acting = "pod-1"
    claims(ordered, hub)
    assert ordered.orders.ack(start).status == "live"


@pytest.mark.feature("hive-pod-parts")
@pytest.mark.parametrize("why", ["both full", "sibling unread", "sibling gone", "sibling draining", "switch off"])
def test_an_order_no_sibling_can_take_is_answered_as_before(
    ordered: SimpleNamespace, hub: Any, monkeypatch: pytest.MonkeyPatch, why: str
) -> None:
    if why == "both full":
        room(ordered.hive, "pod-1", 0)
    elif why == "sibling unread":
        ordered.redis.delete(parts.key(headroom.key(HIVE), "pod-1"))
    elif why == "sibling gone":
        ordered.hive.lose("pod-0")
        room(ordered.hive, "pod-0", 0)
        room(ordered.hive, "pod-1", 15_000)
    elif why == "sibling draining":
        registry.leave(ordered.redis, HIVE, "pod-1", registry.Drain("pod-1", "the hive is stopping"))
    else:
        monkeypatch.setenv(pod_identity.SETTING, "false")
    start = place(ordered)

    claims(ordered, hub)

    assert ordered.orders.ack(start).status == "live"


@pytest.mark.feature("hive-pod-parts")
def test_an_order_past_its_answer_margin_is_answered_by_the_pod_that_reads_it(
    ordered: SimpleNamespace, hub: Any
) -> None:
    late = place(ordered, expires_at=ordered.hive.now + ACK_MARGIN_MS // 2)

    claims(ordered, hub)

    assert Orders(ordered.redis).ack(late) == Ack("failed", {}, "expired")


@pytest.mark.feature("hive-pod-parts")
@pytest.mark.parametrize(
    ("rows", "left"),
    [
        ([("pod-1", "a")], True),
        ([("pod-0", "a"), ("pod-1", "a")], False),
        ([("pod-1", "b")], False),
        ([("pod-gone", "a")], False),
        ([], False),
    ],
)
def test_a_master_order_is_left_only_to_a_live_sibling_with_its_login(
    ordered: SimpleNamespace, rows: list[tuple[str, str]], left: bool
) -> None:
    logins = [{**login(account), "member": pod} for pod, account in rows]
    registry.beat(ordered.redis, HIVE, {"heartbeat_at": ordered.hive.now, "master_logins": logins})
    asked = replace(ordered.order, lane="master", route_kind=ROUTE, slot="a", harness="claude")

    assert pod_room.sibling_takes(ordered.redis, HIVE, asked) is left
    assert pod_room.sibling_takes(ordered.redis, HIVE, replace(asked, route_kind="subscription")) is False


@pytest.mark.feature("hive-pod-parts")
@pytest.mark.parametrize(("switch", "claimed"), [("true", ["pod-1"]), ("false", ["pod-0"])])
def test_a_placed_start_is_claimed_by_the_pod_that_has_room(
    ordered: SimpleNamespace, hub: Any, monkeypatch: pytest.MonkeyPatch, switch: str, claimed: list[str]
) -> None:
    monkeypatch.setenv(pod_identity.SETTING, switch)
    place(ordered)
    begun: list[str] = []

    for pod in ("pod-0", "pod-1"):
        ordered.hive.acting = pod
        claimer(ordered, hub, lambda start: begun.append(ordered.hive.acting) or Mock(), pod).claim_placed()

    assert begun == claimed


@pytest.mark.feature("hive-pod-parts")
def test_a_start_this_pod_began_is_never_left_to_its_sibling(ordered: SimpleNamespace) -> None:
    now = ordered.hive.now
    assert ordered.orders.left(ordered.order, now)

    ordered.redis.hset(ordered.orders.receipt(ordered.order), "started", str(now))

    assert not ordered.orders.left(ordered.order, now)
