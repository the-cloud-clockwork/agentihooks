"""The focus push minutes setting defaults to sixty and keeps zero, to turn the push off, or thirty and above, refusing
one to twenty nine; the focus id list holds the open focused ids first, then the open urgent and ordered ids, once each."""

import json
from importlib import import_module
from typing import Any

import pytest

from scripts.swarm.store import RedisStore, SwarmConfig, SwarmError
from tests.swarm.test_cli import env as env
from tests.swarm.test_cli import run
from tests.swarm.test_freeze import record, task
from tests.swarm.test_order_check import ORDER, ledger_doc

SLUG = "sw"
REFUSED = "^focus push minutes must be 0 to turn the push off or a whole number of 30 or more$"


def minutes(config: SwarmConfig) -> Any:
    return getattr(config, "focus_push_minutes")


def ids(doc: dict[str, Any]) -> Any:
    return import_module("scripts.swarm.focus_push").ids(doc)


def configured(value: int) -> SwarmConfig:
    fields: dict[str, Any] = {"focus_push_minutes": value}
    return SwarmConfig(SLUG, "/repo", 0, 0, **fields)


@pytest.mark.feature("swarm-focus-id-push")
def test_the_focus_push_minutes_default_to_sixty_and_load_for_swarms_stored_before_the_setting() -> None:
    import fakeredis

    assert minutes(SwarmConfig(SLUG, "/repo", 0, 0)) == 60
    store = RedisStore(fakeredis.FakeRedis(decode_responses=True))
    store.create(SwarmConfig(SLUG, "/repo", max_eng=2, max_ci=1))
    store.redis.hdel(store.key(SLUG, "config"), "focus_push_minutes")
    assert minutes(store.config(SLUG)) == 60


@pytest.mark.feature("swarm-focus-id-push")
@pytest.mark.parametrize("kept", [0, 30, 90])
def test_zero_or_thirty_and_above_is_kept(kept: int) -> None:
    assert minutes(configured(kept)) == kept


@pytest.mark.feature("swarm-focus-id-push")
@pytest.mark.parametrize("refused", [1, 29, -30])
def test_one_to_twenty_nine_is_refused(refused: int) -> None:
    with pytest.raises(SwarmError, match=REFUSED):
        configured(refused)


@pytest.mark.feature("swarm-focus-id-push")
def test_swarm_set_stores_the_focus_push_minutes_and_refuses_one_to_twenty_nine(
    env: tuple[Any, ...], capsys: pytest.CaptureFixture[str]
) -> None:
    saved = env[0]
    run(SLUG, "create", "--repo", "/repo")
    capsys.readouterr()
    assert run(SLUG, "set", "focus-push-minutes=30") == 0
    assert json.loads(capsys.readouterr().out)["focus_push_minutes"] == 30
    assert minutes(saved.config(SLUG)) == 30
    assert run(SLUG, "set", "focus-push-minutes=0") == 0
    assert minutes(saved.config(SLUG)) == 0
    for refused in ("1", "29"):
        assert run(SLUG, "set", f"focus-push-minutes={refused}") == 1
        assert minutes(saved.config(SLUG)) == 0


@pytest.mark.feature("swarm-focus-id-push")
def test_focused_ids_come_first_then_urgent_and_ordered_ids_once_each_skipping_finished_work() -> None:
    tasks = [
        task("t1", phase="p2", rank="urgent"),
        task("t2", phase="p2"),
        task("t3", phase="p2", rank="urgent"),
        task("t4"),
        task("t5", phase="p2", rank="urgent", state="done"),
        task("t6", phase="p2", rank="urgent", out_of_scope=True),
        task("t7", phase="p2"),
    ]
    doc = ledger_doc(tasks, record("tasks/t2", "focus"), record("tasks/t1", "focus"), p1=ORDER)
    assert ids(doc) == ["t1", "t2", "t3", "t4"]


@pytest.mark.feature("swarm-focus-id-push")
def test_no_focus_urgent_or_order_gives_no_ids() -> None:
    assert ids(ledger_doc([task("t1"), task("t2", rank="urgent", state="done")])) == []
