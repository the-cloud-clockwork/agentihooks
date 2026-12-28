from collections.abc import Callable
from contextvars import ContextVar
from dataclasses import dataclass, field
from unittest import mock

import pytest

from scripts.tick import engine, registry
from scripts.tick.adapters import inbox as inbox_adapter
from scripts.tick.deadline import Deadline
from scripts.tick.step import Context, Domain, Lane, Result

MARK: ContextVar[str] = ContextVar("mark", default="clean")


class Clock:
    def __init__(self) -> None:
        self.now = 100.0

    def __call__(self) -> float:
        return self.now


class View:
    def read(self, domain: Domain, key: str) -> object | None:
        return None


@dataclass
class FakeStep:
    name: str
    action: Callable[[Context], Result]
    group: str = "tasks"
    lane: Lane = Lane("main")
    budget_s: float = 5.0
    interval_s: float = 0.0
    needs: frozenset[str] = frozenset()
    reads: frozenset[Domain] = frozenset()
    writes: frozenset[Domain] = frozenset()
    effects: frozenset[str] = frozenset()
    feature: str = ""
    seen: list[Context] = field(default_factory=list)

    def run(self, ctx: Context) -> Result:
        self.seen.append(ctx)
        return self.action(ctx)


def done(ctx: Context) -> Result:
    return Result()


def context(clock: Clock, seconds: float = 60.0) -> Context:
    return Context(View(), Deadline.after(seconds, clock=clock))


def test_run_group_runs_group_steps_in_order_and_continues_after_failure_and_exit() -> None:
    clock = Clock()
    ran: list[str] = []

    def note(name: str, error: BaseException | None = None) -> Callable[[Context], Result]:
        def action(ctx: Context) -> Result:
            ran.append(name)
            if error is not None:
                raise error
            return Result()

        return action

    steps = [
        FakeStep("third", note("third"), needs=frozenset({"second"})),
        FakeStep("first", note("first", RuntimeError("boom"))),
        FakeStep("other", note("other"), group="place"),
        FakeStep("second", note("second", SystemExit(3)), needs=frozenset({"first"})),
    ]
    records = engine.run_group("tasks", context(clock), steps)
    assert ran == ["first", "second", "third"]
    assert [(record.name, record.outcome, record.error) for record in records] == [
        ("first", engine.FAILED, "builtins.RuntimeError"),
        ("second", engine.FAILED, "builtins.SystemExit"),
        ("third", engine.OK, ""),
    ]
    assert records[2].result == Result()


def test_overrun_is_recorded_late_and_next_step_still_runs() -> None:
    clock = Clock()

    def slow(ctx: Context) -> Result:
        clock.now += 7.5
        return Result()

    steps = [FakeStep("slow", slow), FakeStep("after", done)]
    records = engine.run_group("tasks", context(clock), steps)
    assert [(record.name, record.outcome) for record in records] == [("slow", engine.LATE), ("after", engine.OK)]
    assert records[0].wall_s == 7.5
    assert records[1].wall_s == 0.0


def test_step_exactly_on_budget_is_ok() -> None:
    clock = Clock()

    def exact(ctx: Context) -> Result:
        clock.now += 5.0
        return Result()

    assert engine.run_step(FakeStep("exact", exact), context(clock)).outcome == engine.OK


def test_failed_record_carries_wall_time() -> None:
    clock = Clock()

    def fail(ctx: Context) -> Result:
        clock.now += 2.0
        raise ValueError("bad")

    record = engine.run_step(FakeStep("fail", fail), context(clock))
    assert (record.outcome, record.wall_s, record.budget_s, record.error, record.result) == (
        engine.FAILED,
        2.0,
        5.0,
        "builtins.ValueError",
        None,
    )


class StepFault(Exception):
    """A step failure defined outside the builtins module."""


def test_failed_record_names_the_exception_module() -> None:
    def fail(ctx: Context) -> Result:
        raise StepFault

    record = engine.run_step(FakeStep("fail", fail), context(Clock()))
    assert record.error == f"{__name__}.StepFault"


def test_each_step_gets_its_own_budget_deadline_capped_by_the_group() -> None:
    clock = Clock()
    roomy = FakeStep("roomy", done, budget_s=5.0)
    capped = FakeStep("capped", done, budget_s=500.0)
    parent = context(clock, 60.0)
    engine.run_group("tasks", parent, [roomy, capped])
    assert roomy.seen[0].deadline.expires_at == 105.0
    assert capped.seen[0].deadline.expires_at == 160.0
    assert roomy.seen[0].deadline.clock is clock
    assert roomy.seen[0].view is parent.view


def test_context_changes_inside_a_step_do_not_leak() -> None:
    clock = Clock()
    seen: list[str] = []

    def mark(ctx: Context) -> Result:
        MARK.set("dirty")
        return Result()

    def read(ctx: Context) -> Result:
        seen.append(MARK.get())
        return Result()

    engine.run_group("tasks", context(clock), [FakeStep("mark", mark), FakeStep("read", read)])
    assert seen == ["clean"]
    assert MARK.get() == "clean"


def test_step_runs_through_timing_call() -> None:
    clock = Clock()
    step = FakeStep("timed", done)
    with mock.patch.object(engine.timing, "within", wraps=engine.timing.within) as call:
        record = engine.run_step(step, context(clock))
    budget, function, ctx = call.call_args.args
    kwargs = dict(call.call_args.kwargs)
    assert callable(kwargs.pop("on_end"))
    assert kwargs == {"lane": "main", "name": "timed"}
    assert budget == 5.0
    assert callable(function)
    assert ctx.deadline.expires_at == 105.0
    assert record.result == Result()


def test_registered_step_records_and_reports_under_its_own_name() -> None:
    import json

    from scripts.swarm import tick_report, timing
    from scripts.swarm.store import RedisStore
    from tests.store_double import StoreDouble

    store = RedisStore(StoreDouble())
    with timing.tick("sw", store), timing.pass_record(store, "sw"):
        engine.run_step(FakeStep("spawn", done), context(Clock()))
        engine._RUNNING[("sw", "spawn")].join(30.0)
    steps = [json.loads(fields["record"]) for _, fields in store.redis.xrange(store.key("sw", "tick:steps"))]
    passes = [json.loads(fields["record"]) for _, fields in store.redis.xrange(store.key("sw", "tick:passes"))]
    assert [row["step"] for row in steps] == ["spawn"]
    assert [row["step"] for row in tick_report.summarize(passes, steps)["steps"]] == ["spawn"]


def test_tick_stop_is_not_swallowed() -> None:
    from scripts.swarm import tick_stop

    def stop(ctx: Context) -> Result:
        raise tick_stop.Stopped

    with pytest.raises(tick_stop.Stopped):
        engine.run_step(FakeStep("stop", stop), context(Clock()))


def test_group_steps_reads_registered_steps_by_default() -> None:
    fresh = registry.Registry()
    later = FakeStep("later", done, needs=frozenset({"earlier"}))
    earlier = FakeStep("earlier", done)
    fresh.register(later)
    fresh.register(earlier)
    fresh.register(FakeStep("elsewhere", done, group="close"))
    with mock.patch.object(registry, "registry", fresh):
        assert engine.group_steps("tasks") == (earlier, later)
        assert [record.name for record in engine.run_group("tasks", context(Clock()))] == ["earlier", "later"]


def test_empty_group_runs_nothing() -> None:
    assert engine.run_group("tasks", context(Clock()), []) == ()


def test_pass_budget_holds_once_and_recovers(monkeypatch: pytest.MonkeyPatch) -> None:
    import json

    from scripts.swarm.store import RedisStore
    from tests.store_double import StoreDouble

    store = RedisStore(StoreDouble())
    monkeypatch.delenv("AGENTIHOOKS_TICK_STAGE", raising=False)
    with mock.patch("scripts.inbox.store.InboxStore") as inbox:
        for _ in range(9):
            store.redis.xadd(store.key("sw", "tick:passes"), {"record": json.dumps({"wall_s": 400.0})})
        assert engine.update_pass_budget(store, "sw") == ""
        inbox.assert_not_called()
        store.redis.xadd(store.key("sw", "tick:passes"), {"record": json.dumps({"wall_s": 400.0})})
        held = engine.update_pass_budget(store, "sw")
        assert held == "holding spawns: 10 of 10 rounds above S1 target 384s"
        assert engine.pass_budget_hold(store, "sw") == held
        assert engine.update_pass_budget(store, "sw") == held
        inbox.assert_called_once_with(store.redis)
        inbox.return_value.send.assert_called_once_with("swarm", "master@sw", held, fyi=True, item_id=mock.ANY)
        for _ in range(10):
            store.redis.xadd(store.key("sw", "tick:passes"), {"record": json.dumps({"wall_s": 384.0})})
        assert engine.update_pass_budget(store, "sw") == ""
        assert engine.pass_budget_hold(store, "sw") == ""
        assert inbox.return_value.send.call_count == 1


@pytest.mark.parametrize(("stage", "target"), [("S1", 384.0), ("S2", 240.0), ("S3", 120.0), ("S4", 100.0)])
def test_pass_budget_uses_selected_stage(stage: str, target: float, monkeypatch: pytest.MonkeyPatch) -> None:
    import json

    from scripts.swarm.store import RedisStore
    from tests.store_double import StoreDouble

    store = RedisStore(StoreDouble())
    monkeypatch.setenv("AGENTIHOOKS_TICK_STAGE", stage)
    for _ in range(10):
        store.redis.xadd(store.key("sw", "tick:passes"), {"record": json.dumps({"wall_s": target})})
    with mock.patch("scripts.inbox.store.InboxStore") as inbox:
        assert engine.update_pass_budget(store, "sw") == ""
        inbox.assert_not_called()
        for _ in range(2):
            store.redis.xadd(store.key("sw", "tick:passes"), {"record": json.dumps({"wall_s": target + 1})})
        assert (
            engine.update_pass_budget(store, "sw") == f"holding spawns: 2 of 10 rounds above {stage} target {target:g}s"
        )
        inbox.return_value.send.assert_called_once()


@pytest.mark.feature("tick-pass-budget-needs-two-outlier-rounds")
def test_pass_budget_needs_two_outlier_rounds_not_one(monkeypatch: pytest.MonkeyPatch) -> None:
    import json

    from scripts.swarm.store import RedisStore
    from tests.store_double import StoreDouble

    store = RedisStore(StoreDouble())
    monkeypatch.delenv("AGENTIHOOKS_TICK_STAGE", raising=False)
    rounds = [167.0, 183.0, 191.0, 281.0, 300.0, 235.0, 276.0, 753.0, 269.0, 200.0]
    with mock.patch("scripts.inbox.store.InboxStore") as inbox:
        for wall_s in rounds:
            store.redis.xadd(store.key("sw", "tick:passes"), {"record": json.dumps({"wall_s": wall_s})})
        assert engine.update_pass_budget(store, "sw") == ""
        inbox.assert_not_called()
        store.redis.xadd(store.key("sw", "tick:passes"), {"record": json.dumps({"wall_s": 400.0})})
        held = engine.update_pass_budget(store, "sw")
        assert held == "holding spawns: 2 of 10 rounds above S1 target 384s"
        inbox.return_value.send.assert_called_once()


@pytest.mark.parametrize("delivered", [False, True])
def test_pass_budget_retries_notification_with_the_same_identity(delivered: bool) -> None:
    import json

    from scripts.inbox.store import DuplicateItem
    from scripts.swarm.store import RedisStore
    from tests.store_double import StoreDouble

    store = RedisStore(StoreDouble())
    for _ in range(10):
        store.redis.xadd(store.key("sw", "tick:passes"), {"record": json.dumps({"wall_s": 1000.0})})
    with mock.patch("scripts.inbox.store.InboxStore") as inbox:
        inbox.return_value.send.side_effect = [
            RuntimeError("unavailable"),
            DuplicateItem("already sent") if delivered else None,
        ]
        with pytest.raises(RuntimeError, match="unavailable"):
            engine.update_pass_budget(store, "sw")
        assert engine.pass_budget_hold(store, "sw")
        held = engine.update_pass_budget(store, "sw")
        assert held
        first, second = inbox.return_value.send.call_args_list
        assert first == second
        assert first.kwargs["item_id"]
        assert engine.update_pass_budget(store, "sw") == held
        assert inbox.return_value.send.call_count == 2


@pytest.mark.parametrize("error", ["permission", "connection"])
def test_pass_budget_treats_a_refused_history_read_as_no_measurement(error: str) -> None:
    import json

    from scripts.storage.errors import NotPermitted
    from scripts.storage.errors import StoreGone as RedisConnectionError
    from scripts.swarm.store import RedisStore
    from tests.store_double import StoreDouble

    refusal = {
        "permission": NotPermitted("User swarm-controller has no permissions to run the 'xrevrange' command"),
        "connection": RedisConnectionError("connection reset"),
    }[error]
    store = RedisStore(StoreDouble())
    for _ in range(10):
        store.redis.xadd(store.key("sw", "tick:passes"), {"record": json.dumps({"wall_s": 1000.0})})
    with (
        mock.patch("scripts.inbox.store.InboxStore") as inbox,
        mock.patch.object(store.redis, "xrevrange", side_effect=refusal) as read,
    ):
        assert engine.update_pass_budget(store, "sw") == ""
        assert engine.pass_budget_hold(store, "sw") == ""
        read.assert_called_once()
        held = json.dumps({"text": "holding spawns: earlier", "notice": "n", "notified": True})
        store.redis.set(store.key("sw", engine.PASS_BUDGET_HOLD), held)
        assert engine.update_pass_budget(store, "sw") == "holding spawns: earlier"
        assert store.redis.get(store.key("sw", engine.PASS_BUDGET_HOLD)) == held
        inbox.assert_not_called()


def test_budget_notice_adapter_preserves_delivery_identity() -> None:
    from scripts.inbox.store import DuplicateItem

    connection = object()
    with mock.patch("scripts.inbox.store.InboxStore") as inbox:
        inbox.return_value.send.side_effect = DuplicateItem("already sent")
        inbox_adapter.notify_pass_budget(connection, "sw", "budget exceeded", "notice")
        inbox.assert_called_once_with(connection)
        inbox.return_value.send.assert_called_once_with(
            "swarm", "master@sw", "budget exceeded", fyi=True, item_id="notice"
        )
