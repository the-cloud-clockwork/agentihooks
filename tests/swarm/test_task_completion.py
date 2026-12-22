"""The task completion check: one read only reviewer, one list per swarm, one seat cron and one poke for no list."""

import time
from dataclasses import replace
from pathlib import Path
from typing import Any

import fakeredis
import pytest
import yaml

from scripts.inbox.store import InboxStore
from scripts.install import PACKAGE_FEATURES_DIR
from scripts.profiles.render import codex_agent_doc
from scripts.swarm import seat_crons, task_list
from scripts.swarm.store import RedisStore, SwarmConfig, SwarmError
from tests.swarm.test_master_clearance import acting, swarm  # noqa: F401

pytestmark = pytest.mark.unit

REVIEWER = PACKAGE_FEATURES_DIR / "agents" / "task-completion-reviewer.md"
EVERY_HALF_HOUR = "19,49 * * * *"
DOC = "gdoc:abc_D-1#Items, in work order|THE REST"
MASTER_SEAT, SLAVE_SEAT = "master@sw", "slave@sw"


def paused(listed: str) -> RedisStore:
    store = RedisStore(fakeredis.FakeRedis(decode_responses=True))
    store.create(replace(SwarmConfig("sw", "/repo", 1, 1, "paused"), task_list=listed))
    return store


def ensure(store: RedisStore) -> list[dict[str, Any]]:
    on = seat_crons.document(store, "sw")
    seat_crons.ensure(on, store.config("sw"), Path("/home/x"))
    return [view for view in seat_crons.aimed(on, SLAVE_SEAT) if view["expression"] == EVERY_HALF_HOUR]


def pokes(store: RedisStore) -> list[str]:
    seat_crons.fire(store, "sw", time.time() + 1)
    return [item.text for item in InboxStore(store.redis).inbox(MASTER_SEAT) if "names no task list" in item.text]


@pytest.mark.feature("task-completion-check")
def test_the_reviewer_ships_read_only_and_takes_no_word_as_proof() -> None:
    front = yaml.safe_load(REVIEWER.read_text().split("---")[1])
    assert front["name"] == "task-completion-reviewer"
    assert not {"Edit", "Write", "NotebookEdit", "Agent"} & set(front["tools"])
    agent = codex_agent_doc(REVIEWER)
    assert agent is not None
    text = agent["developer_instructions"]
    assert "never counts as proof" in text and "Never turn this into `done`" in text


@pytest.mark.feature("task-completion-check")
def test_a_paused_swarm_with_a_list_checks_it_every_half_hour_and_the_master_gets_it_without_a_slave() -> None:
    store = paused(DOC)
    (cron,) = ensure(store)
    assert DOC in cron["payload"] and "repo /repo" in cron["payload"]
    assert "/home/x/.agentihooks/swarm/sw/master/task-completion.md" in cron["payload"]
    assert f"agentihooks msg send {MASTER_SEAT}" in cron["payload"]
    assert 'agentihooks seat limits hold "TASK NAME" --slug sw' in cron["payload"]
    seat_crons.fire(store, "sw", cron["due"])
    assert cron["payload"] in [item.text for item in InboxStore(store.redis).inbox(MASTER_SEAT)]
    assert pokes(store) == []


@pytest.mark.feature("task-completion-check")
def test_a_swarm_without_a_list_gets_one_poke_and_no_cron_until_its_list_is_named_and_removed() -> None:
    store = paused("")
    assert ensure(store) == [] and ensure(store) == []
    assert len(pokes(store)) == 1
    store.update("sw", task_list=task_list.LEDGER)
    (cron,) = ensure(store)
    assert "list ledger:sw," in cron["payload"]
    store.update("sw", task_list="")
    assert ensure(store) == []
    assert len(pokes(store)) == 2


@pytest.mark.feature("task-completion-check")
def test_the_set_command_stores_the_list_and_puts_the_cron_at_once(
    swarm: Any,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from scripts.swarm import cli

    store, _ = swarm
    ensured: list[str] = []
    monkeypatch.setattr(seat_crons, "on_start", lambda store, slug: ensured.append(store.config(slug).task_list))
    acting(monkeypatch, "master@a1b2c3-0001", "demo")
    assert cli.main(["demo", "set", f"task-list={DOC}"]) == 0
    assert cli.main(["demo", "set", "task-list=none"]) == 0
    assert ensured == [DOC, ""]


@pytest.mark.feature("task-completion-check")
@pytest.mark.parametrize("value", ["", "gdoc:abc", "gdoc:abc#", "https://x.test/d/abc", 'gdoc:abc#a"b'])
def test_a_list_that_names_no_document_headings_or_ledger_is_refused(value: str) -> None:
    with pytest.raises(SwarmError, match="task-list takes gdoc:"):
        task_list.setting(value)
