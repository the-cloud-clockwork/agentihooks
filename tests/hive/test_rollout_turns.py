"""Hive rollout turns through the hook command: which turn starts a cool off, and who goes next after a closed window."""

import json
import sys
from datetime import UTC, datetime
from functools import partial
from types import ModuleType
from typing import Any

import pytest

from tests.hive.test_rollout import Cluster, pod, rollout, wall_clock

WAITERS = "agentihooks.io/rollout-waiters"
HIVES = "agentihooks.io/rollout-hives"
HEALTHY = "agentihooks.io/healthy-at"
WINDOW = ["--sync-window-schedule", "0 */3 * * *", "--sync-window-seconds", "7800", "--rollout-seconds", "2220"]
COOL_OFF = 1800
DAY = 86400


def at(hour: int, minute: int, second: int = 0) -> float:
    return datetime(2026, 12, 22, hour, minute, second, tzinfo=UTC).timestamp()


class Hooks:
    """The rollout hooks of hives one and three against one lease; one syncs in a window, three in none."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, start: float) -> None:
        self.module: ModuleType = rollout()
        self.cluster = Cluster()
        self.monkeypatch = monkeypatch
        self.clock = wall_clock(monkeypatch, self.module, lambda now: None)
        self.clock[0] = start
        self.acquire = self.module.acquire
        self.pods = 0
        monkeypatch.setattr(self.module, "Kubernetes", lambda: self.cluster)

    def run(self, action: str, owner: str, *flags: str, timeout: int = 0) -> None:
        self.monkeypatch.setattr(self.module, "acquire", partial(self.acquire, timeout=timeout))
        argv = ["rollout", action, "--name", "shared", "--owner", owner, "--hive-namespace", "hive"]
        self.monkeypatch.setattr(sys, "argv", [*argv, "--deployment", "own", *flags])
        self.module.main()

    def poll(self, owner: str, timeout: int = 0) -> str:
        try:
            self.run("acquire", owner, *(WINDOW if owner == "one" else []), timeout=timeout)
        except TimeoutError:
            return "waiting"
        except SystemExit as closed:
            assert closed.code == self.module.WINDOW_CLOSED_EXIT
            return "closed"
        assert self.holder() == owner
        return "taken"

    def finish(self, owner: str, replaced: bool) -> None:
        if replaced:
            self.replace_worker()
        self.run("release", owner, "--start-probe-seconds", "0")
        assert self.holder() == ""

    def replace_worker(self) -> None:
        self.pods += 1
        self.cluster.pod_reads = [[pod(f"worker-{self.pods}")]]

    def holder(self) -> str:
        return self.cluster.lease["spec"]["holderIdentity"]

    def annotation(self, name: str) -> Any:
        return json.loads(self.cluster.lease["metadata"].get("annotations", {}).get(name, "{}"))

    def started(self, owner: str) -> float:
        return self.annotation(WAITERS)[owner]["started"]


def old_hook_poll(hooks: Hooks, owner: str) -> str:
    """One poll of a hook image that knows only the waiter entries."""
    lease, now = hooks.cluster.lease, hooks.clock[0]
    annotations = lease["metadata"].setdefault("annotations", {})
    recorded: dict[str, dict[str, float]] = json.loads(annotations.get(WAITERS, "{}"))
    waiting = {name: stamp for name, stamp in recorded.items() if now - stamp["renewed"] <= 3600}
    waiting.setdefault(owner, {"started": now, "renewed": now})
    first = min(waiting, key=lambda name: (waiting[name]["started"], name)) == owner
    cooled = not lease["spec"]["holderIdentity"] and now - float(annotations.get(HEALTHY, 0)) >= COOL_OFF
    if first and cooled:
        waiting.pop(owner)
        lease["spec"]["holderIdentity"] = owner
    annotations[WAITERS] = json.dumps(waiting)
    return "taken" if first and cooled else "waiting"


@pytest.mark.feature("hive-rollout-staggered-cooloff")
@pytest.mark.parametrize("turn", ["kept", "replaced", "restarted"])
def test_only_a_turn_that_replaced_a_worker_makes_the_waiting_hive_cool_off(
    monkeypatch: pytest.MonkeyPatch, turn: str
) -> None:
    hooks = Hooks(monkeypatch, at(3, 0))
    assert hooks.poll("three") == "taken"
    hooks.finish("three", replaced=True)
    assert hooks.annotation(HEALTHY) == at(3, 0)
    hooks.clock[0] = at(3, 30)
    assert hooks.poll("three") == "taken"
    assert hooks.poll("one") == "waiting"
    hooks.clock[0] = at(3, 32)
    if turn == "restarted":
        hooks.cluster.pod_reads = [[pod("worker-1", restarts=1)]]
    hooks.finish("three", replaced=turn == "replaced")
    assert hooks.annotation(HEALTHY) == (at(3, 0) if turn == "kept" else at(3, 32))
    assert hooks.poll("one") == ("taken" if turn == "kept" else "waiting")
    hooks.clock[0] = at(4, 2)
    assert hooks.poll("one") == "taken"


@pytest.mark.feature("hive-rollout-staggered-cooloff")
def test_an_empty_turn_still_leaves_the_cool_off_of_the_last_replacement(monkeypatch: pytest.MonkeyPatch) -> None:
    hooks = Hooks(monkeypatch, at(3, 0))
    assert hooks.poll("three") == "taken"
    hooks.finish("three", replaced=True)
    hooks.clock[0] = at(3, 10)
    hooks.run("acquire", "three", "--cool-off-seconds", "0")
    hooks.finish("three", replaced=False)
    assert hooks.poll("one") == "waiting"
    hooks.clock[0] = at(3, 29, 59)
    assert hooks.poll("one") == "waiting"
    hooks.clock[0] = at(3, 30)
    assert hooks.poll("one") == "taken"


@pytest.mark.feature("hive-rollout-staggered-cooloff")
@pytest.mark.parametrize("unknown", ["not started at the start", "missing at the start", "taken by an old hook"])
def test_a_turn_whose_first_workers_are_unknown_starts_the_cool_off(
    monkeypatch: pytest.MonkeyPatch, unknown: str
) -> None:
    hooks = Hooks(monkeypatch, at(3, 0))
    if unknown == "not started at the start":
        hooks.cluster.pod_reads = [[pod("worker-a", ready="False")]]
    answer = hooks.cluster.request

    def missing(method: str, path: str, body: Any = None) -> Any:
        return None if "deployments" in path else answer(method, path, body)

    if unknown == "missing at the start":
        monkeypatch.setattr(hooks.cluster, "request", missing)
    assert hooks.poll("three") == "taken"
    monkeypatch.setattr(hooks.cluster, "request", answer)
    if unknown == "taken by an old hook":
        hooks.cluster.lease["metadata"].get("annotations", {}).pop(HIVES, None)
    hooks.cluster.pod_reads = [[pod("worker-a")]]
    hooks.clock[0] = at(3, 5)
    hooks.finish("three", replaced=False)
    assert hooks.annotation(HEALTHY) == at(3, 5)
    assert hooks.poll("one") == "waiting"


@pytest.mark.feature("hive-rollout-staggered-cooloff")
@pytest.mark.parametrize("replaced", [False, True])
def test_a_turn_that_replaced_only_the_second_worker_starts_the_cool_off(
    monkeypatch: pytest.MonkeyPatch, replaced: bool
) -> None:
    hooks = Hooks(monkeypatch, at(3, 0))
    answer = hooks.cluster.request
    second = ["second-1"]
    both = ("--deployment", "own,second")

    def request(method: str, path: str, body: Any = None) -> Any:
        if "/pods?" in path and path.endswith("app%3Dsecond"):
            return {"items": [pod(second[0])]}
        result = answer(method, path.replace("app%3Dsecond", "app%3Dworker"), body)
        if path.endswith("/deployments/second"):
            result["spec"]["selector"]["matchLabels"] = {"app": "second"}
        return result

    monkeypatch.setattr(hooks.cluster, "request", request)
    hooks.run("acquire", "three", *both)
    assert hooks.annotation(HIVES)["three"]["workers"] == {"worker-a": 0, "second-1": 0}
    if replaced:
        second[0] = "second-2"
    hooks.clock[0] = at(3, 5)
    hooks.run("release", "three", *both, "--start-probe-seconds", "0")
    assert hooks.annotation(HEALTHY) == (at(3, 5) if replaced else {})
    assert hooks.poll("one") == ("waiting" if replaced else "taken")


@pytest.mark.feature("hive-rollout-staggered-cooloff")
def test_a_replacement_in_a_failed_turn_is_cooled_off_by_the_next_turn_that_keeps_it(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    hooks = Hooks(monkeypatch, at(3, 0))
    assert hooks.poll("three") == "taken"
    hooks.replace_worker()
    hooks.run("abandon", "three")
    assert hooks.holder() == ""
    hooks.clock[0] = at(3, 5)
    assert hooks.poll("three") == "taken"
    hooks.finish("three", replaced=False)
    assert hooks.annotation(HEALTHY) == at(3, 5)
    assert hooks.poll("one") == "waiting"


@pytest.mark.feature("hive-rollout-wait-order")
def test_a_hive_shut_out_by_its_window_goes_before_the_hive_that_took_two_turns_meanwhile(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    hooks = Hooks(monkeypatch, at(3, 39))
    assert hooks.poll("three") == "taken"
    hooks.clock[0] = first = at(3, 39, 20)
    assert hooks.poll("one") == "waiting"
    hooks.clock[0] = at(4, 5)
    hooks.finish("three", replaced=True)
    hooks.clock[0] = at(4, 8)
    assert hooks.poll("three") == "waiting"
    assert hooks.poll("one") == "waiting"
    hooks.clock[0] = at(4, 34)
    assert hooks.poll("one") == "closed"
    assert set(hooks.annotation(WAITERS)) == {"three"}
    hooks.clock[0] = at(5, 10)
    assert hooks.poll("three") == "taken"
    hooks.clock[0] = at(5, 50)
    hooks.finish("three", replaced=True)
    hooks.clock[0] = at(6, 19, 19)
    assert hooks.poll("three") == "waiting"
    hooks.clock[0] = at(6, 19, 35)
    assert hooks.poll("one") == "waiting"
    assert hooks.started("one") == first
    hooks.clock[0] = at(6, 20)
    assert hooks.poll("three") == "waiting"
    assert hooks.poll("one") == "taken"
    hooks.clock[0] = at(6, 25)
    hooks.finish("one", replaced=True)
    assert "one" not in hooks.annotation(HIVES)
    assert hooks.poll("one") == "waiting"
    assert hooks.started("one") == at(6, 25)
    hooks.clock[0] = at(6, 55)
    assert hooks.poll("one") == "waiting"
    assert hooks.poll("three") == "taken"


@pytest.mark.feature("hive-rollout-wait-order")
def test_a_failed_turn_keeps_the_place_of_its_hive(monkeypatch: pytest.MonkeyPatch) -> None:
    hooks = Hooks(monkeypatch, at(3, 0))
    assert hooks.poll("one") == "taken"
    hooks.clock[0] = at(3, 5)
    assert hooks.poll("three") == "waiting"
    hooks.run("abandon", "one")
    hooks.clock[0] = at(3, 6)
    assert hooks.poll("one") == "taken"
    assert hooks.annotation(HIVES)["one"]["since"] == at(3, 0)


@pytest.mark.feature("hive-rollout-wait-order")
@pytest.mark.parametrize(("away", "kept"), [(DAY, True), (DAY + 1, False)])
def test_a_hive_that_never_comes_back_leaves_nothing_after_a_day(
    monkeypatch: pytest.MonkeyPatch, away: int, kept: bool
) -> None:
    hooks = Hooks(monkeypatch, at(4, 0))
    assert hooks.poll("three") == "taken"
    hooks.clock[0] = seen = at(4, 33)
    assert hooks.poll("one") == "waiting"
    hooks.clock[0] = at(4, 34)
    hooks.finish("three", replaced=False)
    assert hooks.poll("one") == "closed"
    assert WAITERS not in hooks.cluster.lease["metadata"]["annotations"]
    hooks.clock[0] = seen + away
    assert hooks.poll("three") == "taken"
    assert set(hooks.annotation(HIVES)) == ({"one", "three"} if kept else {"three"})
    hooks.finish("three", replaced=False)
    assert (HIVES in hooks.cluster.lease["metadata"].get("annotations", {})) is kept


@pytest.mark.feature("hive-rollout-wait-order")
def test_an_old_hook_image_gives_way_to_the_first_wait_and_keeps_the_records(monkeypatch: pytest.MonkeyPatch) -> None:
    hooks = Hooks(monkeypatch, at(3, 0))
    assert hooks.poll("three") == "taken"
    hooks.clock[0] = first = at(3, 1)
    assert old_hook_poll(hooks, "one") == "waiting"
    hooks.clock[0] = at(3, 1, 5)
    assert hooks.poll("one") == "waiting"
    assert hooks.annotation(HIVES)["one"]["since"] == first
    hooks.clock[0] = at(3, 2)
    assert hooks.poll("one") == "waiting"
    hooks.clock[0] = at(3, 20)
    hooks.finish("three", replaced=True)
    hooks.clock[0] = at(4, 34)
    assert hooks.poll("one") == "closed"
    hooks.clock[0] = at(6, 1)
    hooks.cluster.lease["metadata"]["annotations"][HEALTHY] = str(at(5, 40))
    assert old_hook_poll(hooks, "three") == "waiting"
    hooks.clock[0] = at(6, 2)
    assert hooks.poll("one") == "waiting"
    assert hooks.started("one") == first
    hooks.clock[0] = at(6, 10)
    assert old_hook_poll(hooks, "three") == "waiting"
    assert hooks.annotation(HIVES)["one"]["since"] == first
    assert hooks.poll("one") == "taken"
    assert set(hooks.annotation(WAITERS)) == {"three"}


@pytest.mark.feature("hive-rollout-wait-order")
def test_two_hives_writing_at_once_both_keep_their_first_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    hooks = Hooks(monkeypatch, at(3, 0))
    assert hooks.poll("other") == "taken"
    answer = hooks.cluster.request
    raced: list[str] = []
    contender = "three"

    def race(method: str, path: str, body: Any = None) -> Any:
        if method == "PUT" and not raced:
            raced.append(path)
            assert hooks.poll(contender) == "waiting"
            raise hooks.module.Conflict()
        return answer(method, path, body)

    monkeypatch.setattr(hooks.cluster, "request", race)
    assert hooks.poll("one", timeout=5) == "waiting"
    assert len(raced) == 1
    records = hooks.annotation(HIVES)
    assert {name: records[name]["since"] for name in ("one", "three")} == {"one": at(3, 0, 5), "three": at(3, 0)}
    hooks.finish("other", replaced=False)
    raced.clear()
    contender = "one"
    assert hooks.poll("three", timeout=5) == "taken"
    assert len(raced) == 1
    assert set(hooks.annotation(HIVES)) == {"one", "three"}
