import time
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.swarm import redis_budget
from scripts.swarm.health import merge_stall, night_watch
from scripts.swarm.store import MANUAL_SCALING, RedisStore, SwarmConfig

pytestmark = pytest.mark.unit

SLUG = "sw"
STALL_S = 0.05


class Stalled:
    def __init__(self, client):
        self.client, self.calls = client, 0

    def __getattr__(self, name):
        attr = getattr(self.client, name)
        if not callable(attr):
            return attr

        def call(*args, **kwargs):
            self.calls += 1
            time.sleep(STALL_S)
            return attr(*args, **kwargs)

        return call


def stalled_store():
    from scripts.swarm import fencing
    from tests.store_double import StoreDouble

    fake = StoreDouble()
    RedisStore(fake).create(SwarmConfig(SLUG, "/repo", max_eng=1, max_ci=0, max_plan=0, scaling=MANUAL_SCALING))
    RedisStore(fake).update(SLUG, state="running")
    fencing.read(RedisStore(fake), SLUG)
    return RedisStore(Stalled(fake))


def watch(store):
    runtime = SimpleNamespace(live_names=lambda: set())
    return night_watch.Watch(store, SLUG, SimpleNamespace(), runtime, {"tasks": []}, 1_000, False, lambda: [])


@pytest.mark.wall_clock
def test_a_stalled_redis_ends_the_pass_within_its_budget_and_records_a_skip(monkeypatch):
    monkeypatch.setattr(night_watch, "BUDGET_S", 0.2)
    monkeypatch.setattr(merge_stall, "findings", lambda *args: [])
    store = stalled_store()

    started = time.monotonic()
    actions = night_watch.run(watch(store))

    assert time.monotonic() - started < 0.2 + 2 * STALL_S + 1
    assert store.redis.calls <= 0.2 / STALL_S + 2
    assert actions == ["skipped the rest of the night watch pass: its 0.2 second Redis budget is spent"]
    assert night_watch.read(RedisStore(store.redis.client), SLUG)["at"] == 1_000


def test_a_pass_inside_its_budget_saves_its_state_and_records_no_skip(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(merge_stall, "findings", lambda *args: [])
    store = stalled_store()

    assert night_watch.run(watch(store)) == []
    assert night_watch.read(store, SLUG) == {"at": 1_000, night_watch.SEAT: {"since": 1_000}, "generation": 1}


def test_a_redis_failure_records_a_skip_instead_of_failing_the_tick(capsys):
    from scripts.storage.errors import StoreSilent

    def timed_out(*args):
        raise StoreSilent("Timeout reading from socket")

    store = SimpleNamespace(redis=SimpleNamespace(get=timed_out), key=lambda *parts: ":".join(parts))

    assert night_watch.run(watch(store)) == [
        "skipped the rest of the night watch pass: Redis failed: Timeout reading from socket"
    ]
    assert capsys.readouterr().err == (
        "night watch skipped the rest of its pass, Redis failed: Timeout reading from socket\n"
    )


class SetRefused(Stalled):
    def __getattr__(self, name: str) -> Any:
        if name not in ("set", "eval", "run_step"):
            return getattr(self.client, name)

        def refused(*args: Any, **kwargs: Any) -> None:
            from scripts.storage.errors import StoreGone

            raise StoreGone("Connection reset by peer")

        return refused


def test_a_failed_state_save_records_a_skip(monkeypatch, capsys):
    from tests.store_double import StoreDouble

    monkeypatch.setattr(merge_stall, "findings", lambda *args: [])
    fake = StoreDouble()
    RedisStore(fake).create(SwarmConfig(SLUG, "/repo", max_eng=1, max_ci=0, max_plan=0, scaling=MANUAL_SCALING))
    RedisStore(fake).update(SLUG, state="running")

    assert night_watch.run(watch(RedisStore(SetRefused(fake)))) == [
        "skipped the rest of the night watch pass: Redis failed: Connection reset by peer"
    ]
    assert (
        capsys.readouterr().err == "night watch skipped the rest of its pass, Redis failed: Connection reset by peer\n"
    )


def test_a_spent_budget_refuses_the_next_call_without_reaching_redis():
    client = SimpleNamespace(get=lambda key: pytest.fail("a spent budget reached Redis"), name="client")
    budget = redis_budget.Budget(client, 0)

    assert budget.name == "client"
    with pytest.raises(redis_budget.Spent, match="^its 0 second Redis budget is spent$"):
        budget.get("key")
    assert budget.why == "its 0 second Redis budget is spent"


def test_a_budget_passes_calls_through_while_time_remains():
    client = SimpleNamespace(get=lambda key, default=None: (key, default))

    assert redis_budget.Budget(client, 60).get("key", default=1) == ("key", 1)
    assert redis_budget.Budget(client, 60).why == ""


def test_a_budget_refuses_at_its_exact_deadline(monkeypatch):
    monkeypatch.setattr(redis_budget.time, "monotonic", lambda: 100.0)
    budget = redis_budget.Budget(SimpleNamespace(get=lambda key: pytest.fail("reached Redis at the deadline")), 0)

    with pytest.raises(redis_budget.Spent):
        budget.get("key")
