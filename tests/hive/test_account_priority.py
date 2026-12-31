import json
from collections.abc import Iterator
from dataclasses import asdict, replace
from types import SimpleNamespace
from typing import Any, cast

import pytest

from scripts import launch_admission
from scripts import seat_priority as p
from scripts.events.bus import Bus
from scripts.events.config import BusConfig
from scripts.events.memory import open_bus
from scripts.hive import account_priority
from scripts.hive import account_slots as a
from scripts.hub import slots as hub_slots
from scripts.swarm import runtime


@pytest.fixture
def rig() -> Iterator[SimpleNamespace]:
    now = [1_000]
    bus = cast(Bus, open_bus(BusConfig(), clock=lambda: now[0]))
    report = {"slots": [{"harness": "claude", "account": "a", "cap": 1}], "sessions": {}}
    first = a.Slots(bus, "one", lambda: report, lambda: now[0])
    second = a.Slots(bus, "two", lambda: report, lambda: now[0])
    yield SimpleNamespace(first=first, second=second, report=report, bus=bus, now=now)
    bus.close()


@pytest.mark.feature("seat-priority-account-order")
@pytest.mark.parametrize(
    "higher,lower",
    [
        ("master", "expert"),
        ("master", "slave"),
        ("master", "eng"),
        ("slave", "eng"),
        ("expert", "slave"),
        ("expert", "eng"),
    ],
)
def test_a_higher_account_wait_keeps_the_next_opening_across_hives(
    rig: SimpleNamespace, higher: str, lower: str
) -> None:
    assert rig.first.take("old", "claude", "a") == "a"
    request = p.Request("next", higher)
    assert rig.first.take("next", "claude", "a", priority=request) is None
    rig.first.release("old", "claude", "a")

    assert rig.second.take("lower", "claude", "a", priority=p.Request("lower", lower)) == (
        "a" if higher == "expert" else None
    )
    if higher == "expert":
        rig.second.release("lower", "claude", "a")
    assert rig.first.take("next", "claude", "a", priority=request) == "a"


@pytest.mark.feature("seat-priority-account-order")
@pytest.mark.parametrize("higher", ["master", "expert"])
def test_account_order_uses_the_profile_and_never_the_master_ownership_flag(
    rig: SimpleNamespace, higher: str
) -> None:
    request = p.Request("first", "review", higher)
    rig.first.wait("first", "claude", "a", request, "session ceiling")
    value = json.loads(rig.bus.state("account-slots").get(a.key("claude", "a")).value)
    assert account_priority.waits(value)[0].request.profile == higher

    blocked = higher != "expert"
    assert rig.second.take("worker", "claude", "a", master=True, priority=p.Request("worker", "eng")) == (
        None if blocked else "a"
    )
    if not blocked:
        rig.second.release("worker", "claude", "a")
    assert rig.first.take("first", "claude", "a", priority=request) == "a"


@pytest.mark.feature("seat-priority-account-order")
def test_an_account_request_counts_neither_its_own_reservation_nor_its_predecessor_twice(
    rig: SimpleNamespace,
) -> None:
    request = p.Request("next", "expert", owner="intent")
    assert rig.first.take("old", "claude", "a", priority=replace(request, member="old")) == "a"
    assert rig.first.take("next", "claude", "a", previous="old", priority=request) == "a"
    assert rig.first.take("next", "claude", "a", previous="old", priority=request) == "a"
    rig.first.release("next", "claude", "a", previous="old")
    state = json.loads(rig.bus.state("account-slots").get(a.key("claude", "a")).value)
    assert set(state["holders"]) == {"old"}


@pytest.mark.feature("seat-priority-account-order")
def test_an_account_wait_keeps_only_its_account(rig: SimpleNamespace) -> None:
    rig.report["slots"].append({"harness": "claude", "account": "b", "cap": 1})
    rig.first.wait("expert", "claude", "a", p.Request("expert", "expert"), "no account")

    assert rig.second.take("worker", "claude", "b", priority=p.Request("worker", "eng")) == "b"


@pytest.mark.feature("seat-priority-account-order")
def test_an_account_grant_retries_a_higher_wait_arriving_during_compare_and_set(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    state = rig.bus.state("account-slots")
    update = state.update
    raced = False
    rig.first.heartbeat(rig.report, {})

    def race(name: str, value: bytes, revision: int) -> Any:
        nonlocal raced
        if not raced and "worker" in json.loads(value).get("holders", {}):
            raced = True
            rig.first.wait("master", "claude", "a", p.Request("master", "master"), "no slot")
        return update(name, value, revision)

    monkeypatch.setattr(state, "update", race)

    assert rig.second.take("worker", "claude", "a", priority=p.Request("worker", "eng")) is None
    assert raced
    assert rig.first.take("master", "claude", "a", priority=p.Request("master", "master")) == "a"


@pytest.mark.feature("seat-priority-account-order")
def test_a_terminal_account_execution_frees_its_holder_and_wait_without_a_quota_row(rig: SimpleNamespace) -> None:
    expert = p.Request("expert", "expert")
    rig.first.wait("expert", "claude", "a", expert, "no slot")
    assert rig.first.take("expert", "claude", "a", priority=expert) == "a"
    rig.first.heartbeat({"slots": [], "sessions": {}}, {"expert": {"pane": {"state": "exited"}}})

    assert rig.second.take("worker", "claude", "a", priority=p.Request("worker", "eng")) == "a"


@pytest.mark.feature("seat-priority-account-order")
def test_a_failed_account_launch_preserves_the_wait_until_verified_seating(rig: SimpleNamespace) -> None:
    expert = p.Request("master", "master")
    rig.first.wait("expert", "claude", "a", expert, "no slot")

    def failed(account: str) -> None:
        raise RuntimeError("binding refused")

    with pytest.raises(RuntimeError, match="binding refused"):
        rig.first.launch("expert", "claude", "a", failed, priority=expert)
    assert rig.second.take("worker", "claude", "a", priority=p.Request("worker", "eng")) is None
    assert rig.first.launch("expert", "claude", "a", lambda account: "seated", priority=expert) == "seated"
    rig.first.release("expert", "claude", "a")
    assert rig.second.take("worker", "claude", "a", priority=p.Request("worker", "eng")) == "a"


@pytest.mark.feature("seat-priority-account-order")
def test_seating_on_another_account_clears_the_intents_old_wait_only(rig: SimpleNamespace) -> None:
    rig.report["slots"].append({"harness": "claude", "account": "b", "cap": 1})
    expert = p.Request("expert", "expert", owner="intent")
    rig.first.wait("expert", "claude", "a", expert, "no account")
    rig.first.wait("expert", "claude", "b", expert, "no account")
    rig.first.wait("other", "claude", "b", p.Request("other", "master"), "no account")
    rig.first.launch("expert", "claude", "a", lambda account: "seated", priority=expert)

    assert rig.second.take("worker", "claude", "b", priority=p.Request("worker", "eng")) is None
    rig.first.release("other", "claude", "b")
    assert rig.second.take("worker-b", "claude", "b", priority=p.Request("worker-b", "eng")) == "b"
    rig.first.release("expert", "claude", "a")
    assert rig.second.take("worker", "claude", "a", priority=p.Request("worker", "eng")) == "a"


@pytest.mark.feature("seat-priority-account-order")
def test_remote_account_requests_carry_the_actual_typed_identity() -> None:
    sent: list[dict[str, Any]] = []
    request = p.Request("rig/next", "review", "expert", owner="rig/intent")
    remote = a.Remote(lambda message: sent.append(message) or "a", "one", lambda: {"slots": []})

    assert remote.take("next", "claude", "a", priority=request) == "a"
    assert sent[0]["priority"] == asdict(request)
    assert "master" not in sent[0]


@pytest.mark.feature("seat-priority-account-order")
@pytest.mark.parametrize(("lane", "expected"), [("master", None), ("slave", None), ("expert", "a")])
def test_the_hub_honors_the_identity_on_its_final_account_grant(
    rig: SimpleNamespace, lane: str, expected: str | None
) -> None:
    expert = p.Request("expert", lane)
    rig.first.wait("expert", "claude", "a", expert, "session ceiling")
    request = {
        "op": "take",
        "hive": "two",
        "execution": "worker",
        "harness": "claude",
        "preferred": "a",
        "report": rig.report,
        "priority": asdict(p.Request("worker", "eng")),
    }

    answer = json.loads(hub_slots.handle(rig.bus, "slots.rig.two", json.dumps(request).encode(), lambda: rig.now[0]))

    assert answer == {"ok": True, "result": expected}


@pytest.mark.feature("seat-priority-account-order")
def test_runtime_account_preflight_preserves_the_actual_selected_profile(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[p.Request] = []
    request = p.Request("rig/next", "review", "expert", owner="rig/intent")

    def room(hive: str, execution: str, harness: str, account: str, *, priority: p.Request) -> bool:
        seen.append(priority)
        return False

    monkeypatch.setattr(a, "room", room)
    assert not runtime._slot_room({"account_slot_hive": "one", "execution_id": "next"}, "claude", "a", request)
    assert seen == [request]


@pytest.mark.feature("seat-priority-account-order")
def test_native_session_ceiling_refusal_records_the_account_wait_before_returning(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.events import factory

    def refused(harness: str, account: str, environ: dict[str, str]) -> None:
        raise RuntimeError("session ceiling cap: 1 of 1")

    monkeypatch.setattr(a.local_secret, "refusal", lambda: "")
    monkeypatch.setattr(launch_admission, "check_account", refused)
    monkeypatch.setattr(a, "_slots", lambda *args: rig.first)
    monkeypatch.setattr(factory, "open_bus", lambda config: SimpleNamespace(close=lambda: None))
    environ = {a.HIVE_ENV: "one", a.EXECUTION_ENV: "expert", launch_admission.LANE: "expert"}

    with pytest.raises(a.Unavailable, match="session ceiling cap: 1 of 1"):
        a.execute("claude", "a", environ, lambda child: pytest.fail("must not launch"))
    value = json.loads(rig.bus.state("account-slots").get(a.key("claude", "a")).value)
    assert account_priority.waits(value)[0].request.lane == "expert"
    assert rig.second.take("worker", "claude", "a", priority=p.Request("worker", "eng")) == "a"


@pytest.mark.feature("seat-priority-account-order")
def test_a_native_successor_preserves_the_managed_tasks_account_owner(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(launch_admission, "predecessor", lambda environ, live: None)
    launch_admission.CURRENT.set(None)
    launch_admission.RESOURCE.set(None)
    environ = {a.OWNER_ENV: "rig/task"}
    launch_admission._account_identity(environ, launch_admission.Scope("one", "rig", "expert", "next"), [])

    assert environ[a.OWNER_ENV] == "rig/task"
    assert account_priority.identity(environ).identity == "rig/task"
    assert account_priority.identity(environ).lane == "expert"
    assert account_priority.identity(environ).member == "rig/next"


@pytest.mark.feature("seat-priority-account-order")
def test_native_slot_and_account_requests_share_the_managed_task_owner(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[p.Request] = []
    prepared: list[p.Request] = []
    monkeypatch.setattr(launch_admission, "_store", lambda environ: SimpleNamespace(redis=object()))
    monkeypatch.setattr(launch_admission, "sessions", lambda: [])
    monkeypatch.setattr(
        launch_admission, "_scope", lambda *args: launch_admission.Scope("one", "rig", "expert", "next")
    )
    monkeypatch.setattr(launch_admission, "_records", lambda *args: [])
    monkeypatch.setattr(
        launch_admission, "_host_limits", lambda *args: ([launch_admission.Limit("hive room", 0, 1)], 1)
    )
    monkeypatch.setattr(launch_admission, "_lane_limits", lambda *args: [])
    monkeypatch.setattr(launch_admission, "_budgets", lambda *args: ())
    monkeypatch.setattr(launch_admission, "_account_identity", lambda *args: None)

    def prepare(redis: object, environ: object, request: p.Request, harness: str, *, dry_run: bool = False) -> bool:
        prepared.append(request)
        return True

    def claim(store: object, request: Any, room: object, *, dry_run: bool) -> None:
        seen.append(request.identity)

    monkeypatch.setattr(launch_admission.native_priority_wait, "prepare", prepare)
    monkeypatch.setattr(launch_admission, "_claim", claim)
    environ = {a.OWNER_ENV: "rig/task", launch_admission.SESSION: "prior", "AGENTIHOOKS_PROFILE": "expert"}

    assert launch_admission.check(environ, "next", "claude")
    assert seen[0].identity == "rig/task"
    assert prepared[0].identity == "rig/task"


@pytest.mark.feature("seat-priority-account-order")
def test_native_retries_with_new_execution_tokens_clear_the_same_actor_wait(rig: SimpleNamespace) -> None:
    environ = {
        a.EXECUTION_ENV: "first-execution",
        a.OWNER_ENV: "rig/task",
        "AGENTIHOOKS_SLOT_MEMBER": "rig/expert",
        launch_admission.LANE: "expert",
    }
    rig.first.wait("first-execution", "claude", "a", account_priority.identity(environ), "session ceiling")
    environ[a.EXECUTION_ENV] = "next-execution"

    rig.first.launch(
        "next-execution", "claude", "a", lambda account: "seated", priority=account_priority.identity(environ)
    )
    rig.first.release("next-execution", "claude", "a")

    assert rig.second.take("worker", "claude", "a", priority=p.Request("worker", "eng")) == "a"


@pytest.mark.feature("seat-priority-account-order")
def test_late_account_seating_cannot_clear_a_newer_successors_wait(rig: SimpleNamespace) -> None:
    old = p.Request("rig/old", "master", owner="rig/task")
    newer = replace(old, member="rig/new")
    rig.first.wait("old-execution", "claude", "a", old, "session ceiling")
    rig.first.wait("new-execution", "claude", "a", newer, "session ceiling")

    rig.first.seated("old-execution", old)

    assert rig.second.take("worker", "claude", "a", priority=p.Request("worker", "eng")) is None


@pytest.mark.feature("seat-priority-account-order")
def test_a_seated_successor_releases_its_predecessors_account_wait(rig: SimpleNamespace) -> None:
    old = p.Request("rig/old", "expert", owner="rig/task")
    newer = replace(old, member="rig/new")
    rig.first.wait("old-execution", "claude", "a", old, "session ceiling")

    rig.first.launch("new-execution", "claude", "a", lambda account: "seated", previous="old-execution", priority=newer)
    rig.first.release("new-execution", "claude", "a")

    assert rig.second.take("worker", "claude", "a", priority=p.Request("worker", "eng")) == "a"


def older_hub(refused_op: str, reason: str, sent: list[str]) -> a.Remote:
    def answer(subject: str, data: bytes, timeout_ms: int) -> bytes:
        request = json.loads(data)
        sent.append(request["op"])
        if request["op"] == refused_op:
            return json.dumps({"ok": False, "error": reason}).encode()
        return json.dumps({"ok": True, "result": "a" if request["op"] == "take" else None}).encode()

    bus = SimpleNamespace(request=answer)
    return a.Remote(a.asker(bus, "rig", "one"), "one", lambda: {"slots": []})


@pytest.mark.feature("seat-priority-account-order")
def test_an_older_hub_without_seated_keeps_the_granted_launch_and_logs_it(caplog: pytest.LogCaptureFixture) -> None:
    sent: list[str] = []
    invoked: list[str] = []
    remote = older_hub("seated", "unknown slot operation 'seated'", sent)
    result = remote.launch("next", "codex", "a", lambda account: invoked.append(account) or "started")
    assert result == "started"
    assert invoked == ["a"]
    assert sent == ["take", "seated"]
    assert "unknown slot operation 'seated'" in caplog.text


@pytest.mark.parametrize(
    "operation,reason",
    [
        ("take", "unknown slot operation 'seated'"),
        ("seated", "account scope refused"),
        ("seated", "unknown slot operation 'wait'"),
        ("seated", "unknown slot operation 'seated' for another request"),
    ],
)
@pytest.mark.feature("seat-priority-account-order")
def test_old_hub_compatibility_preserves_every_other_refusal(operation: str, reason: str) -> None:
    sent: list[str] = []
    invoked: list[str] = []
    remote = older_hub(operation, reason, sent)
    with pytest.raises(a.Unavailable):
        remote.launch("next", "codex", "a", lambda account: invoked.append(account) or "started")
    assert invoked == ([] if operation == "take" else ["a"])
    assert sent == (["take"] if operation == "take" else ["take", "seated"])
