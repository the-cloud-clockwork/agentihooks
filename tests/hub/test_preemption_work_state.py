from types import SimpleNamespace
from typing import Any, cast

import pytest

from scripts.hive.orders import Orders
from scripts.swarm import preempt
from tests.hub.test_preemption_placement import asks
from tests.hub.test_preemption_placement import rig as rig


@pytest.mark.parametrize("critical", [False, True])
@pytest.mark.parametrize("safe", [None, False])
@pytest.mark.feature("seat-priority-work-safety")
def test_urgency_and_a_zero_delay_never_bypass_unknown_or_unpublished_work(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, critical: bool, safe: bool | None
) -> None:
    monkeypatch.setenv(preempt.PUSHED_MINUTES, "0")
    placement = cast(
        preempt.Placement,
        SimpleNamespace(eligible=lambda *args: True, pushed=lambda *args: None, safe=lambda *args: safe),
    )

    assert not preempt._askable(placement, "eng", {"critical": critical}, rig.rows, rig.now.ms, rig.holder)


@pytest.mark.parametrize(
    "reply",
    ["pending", "unknown", "dirty", "unpushed", "stale", "future", "execution", "generation", "malformed"],
)
@pytest.mark.feature("seat-priority-work-safety")
def test_the_hub_protects_work_until_its_own_hive_answers_for_this_execution(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, reply: str
) -> None:
    calls: list[tuple[str, Any]] = []

    def command(orders: Orders, hive: str, order: Any) -> Any:
        calls.append((hive, order))
        if reply == "pending":
            return None
        state: dict[str, Any] = {
            "execution_id": rig.holder.execution_id,
            "generation": rig.holder.generation,
            "observed_at": rig.now.ms,
            "known": True,
            "dirty": False,
            "unpushed": False,
        }
        if reply in ("dirty", "unpushed"):
            state[reply] = True
        elif reply == "unknown":
            state["known"] = False
        elif reply == "stale":
            state["observed_at"] = rig.now.ms - 10 * 60_000
        elif reply == "future":
            state["observed_at"] = rig.now.ms + 1
        elif reply == "execution":
            state["execution_id"] = "another"
        elif reply == "generation":
            state["generation"] += 1
        elif reply == "malformed":
            state["known"] = "yes"
        return SimpleNamespace(status="done", work_state=state)

    monkeypatch.setattr(Orders, "command", command)

    assert asks(rig) == []
    assert calls and all(hive == "remote" for hive, _ in calls)
    assert all(order.execution_id == rig.holder.execution_id for _, order in calls)


@pytest.mark.feature("seat-priority-work-safety")
def test_a_fresh_clean_own_hive_reply_allows_the_existing_cooperative_request(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[Any] = []

    def command(orders: Orders, hive: str, order: Any) -> Any:
        assert hive == "remote"
        calls.append(order)
        return SimpleNamespace(
            status="done",
            work_state={
                "execution_id": rig.holder.execution_id,
                "generation": rig.holder.generation,
                "observed_at": rig.now.ms,
                "known": True,
                "dirty": False,
                "unpushed": False,
            },
        )

    monkeypatch.setattr(Orders, "command", command)

    assert asks(rig) == ["lower"]
    assert calls and all(order.action == "work_state" for order in calls)


@pytest.mark.feature("seat-priority-work-safety")
def test_a_delayed_own_hive_receipt_is_read_on_the_next_pass_without_reusing_it_forever(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.hive.orders import DONE, Ack
    from scripts.hub import preemption

    calls: list[Any] = []
    monkeypatch.setattr(Orders, "command", lambda orders, hive, order: calls.append(order))
    assert asks(rig) == []
    order = calls[-1]
    observed = rig.now.ms
    ack = Ack(
        DONE,
        {},
        work_state={
            "execution_id": rig.holder.execution_id,
            "generation": rig.holder.generation,
            "observed_at": observed,
            "known": True,
            "dirty": False,
            "unpushed": False,
        },
    )
    rig.store.redis.hset(Orders(rig.store.redis).command_receipt("remote", order.id), "ack", ack.encode())

    rig.now.ms += preemption.INTERVAL_MS
    for record in rig.records.values():
        record["heartbeat_at"] = rig.now.ms
    rig.reactor.poll()

    assert calls[-1].id != order.id
    from scripts.inbox.store import InboxStore

    assert len(InboxStore(rig.store.redis).open_items(rig.holder.name)) == 1
    assert not preemption._safe(rig.store, "fixture", observed + 2 * preemption.INTERVAL_MS, rig.holder)


@pytest.mark.feature("seat-priority-work-safety")
def test_a_placement_without_a_work_safety_source_protects_the_holder(rig: SimpleNamespace) -> None:
    assert not preempt._askable(preempt.Placement(), "eng", {"critical": True}, rig.rows, rig.now.ms, rig.holder)
