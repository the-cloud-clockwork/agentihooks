"""A hive worker's login keeps the answers of a close proof and the repair of a red round, and nothing beside them."""

import argparse
import json
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.feature_checks import hive_close_answers
from scripts.storage.errors import NotPermitted
from scripts.swarm import ci_only_sources, cli, dev_push_watch, tests_only_proof
from scripts.swarm import store as swarm_store
from tests.helpers.seat import SLUG
from tests.store_double import StoreDouble
from tests.swarm.test_hive_fix_close import HIVE, signed_in

pytestmark = pytest.mark.unit

ME = "engineer@323133-0001"


@pytest.fixture
def store(monkeypatch: pytest.MonkeyPatch) -> Any:
    client = StoreDouble()

    def agents(slug: str) -> list[Any]:
        return [SimpleNamespace(name=ME, state="running")]

    monkeypatch.setattr(swarm_store, "shared_client", lambda: client)
    return SimpleNamespace(redis=client, agents=agents)


@pytest.mark.feature("hive-close-answers-kept")
def test_the_answers_of_a_close_on_a_hive_are_read_from_the_store_at_the_next_try(
    store: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[str] = []

    def jobs() -> list[str]:
        asked.append("jobs")
        return ["green"]

    def judged(*_: object) -> ci_only_sources.Held:
        asked.append("sources")
        return ci_only_sources.Held("scripts/a.py", "a session loads it")

    monkeypatch.setattr(ci_only_sources, "_judged", judged)
    with signed_in(store, HIVE):
        for _ in range(2):
            assert tests_only_proof.remembered("jobs", ("o/r", 1), jobs) == ["green"]
            found = ci_only_sources.place("o/r", "a" * 40, {"scripts/a.py"}, lambda path: None)
            assert found == ci_only_sources.Held("scripts/a.py", "a session loads it")

    assert asked == ["jobs", "sources"]


@pytest.mark.feature("hive-close-answers-kept")
def test_a_worker_of_a_hive_takes_the_repair_of_a_red_round(
    store: Any, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(cli, "_me", lambda *_: SimpleNamespace(name=ME))
    url = "https://github.com/o/r/actions/runs/900"
    with signed_in(store, HIVE):
        dev_push_watch.repair_command(store, argparse.Namespace(slug=SLUG, url=url))

    assert json.loads(capsys.readouterr().out) == {"round": url, "holder": ME, "yours": True}


@pytest.mark.feature("hive-close-answers-kept")
@pytest.mark.parametrize("key", hive_close_answers.beside(), ids=lambda key: key.partition(":")[2])
def test_the_records_beside_them_stay_refused(store: Any, key: str) -> None:
    with signed_in(store, HIVE), pytest.raises(NotPermitted):
        store.redis.set(key, "1")
    assert store.redis.get(key) is None
