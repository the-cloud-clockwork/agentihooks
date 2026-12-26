import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace
from typing import Any, cast

import pytest

from scripts.events.record_names import PARTS as PARTS_ROOT
from scripts.inbox.record_layout import PIECE
from scripts.inbox.records import NAMED
from scripts.swarm import commands
from scripts.swarm.store import RedisStore
from tests.store_double_client import MemoryRecords, StoreDouble

pytestmark = pytest.mark.unit

PARTS = ("agents", "tasks", "findings", "handoffs", "doctor", "promotion")
READERS = 3


def published(marker: str) -> str:
    return json.dumps({"status": {name: [{"id": f"{marker}-{name}"}] for name in PARTS}, "workspaces": {}})


@pytest.mark.feature("ledger-page-bounded-section-loads")
def test_part_reads_of_one_published_status_share_one_parse(monkeypatch: pytest.MonkeyPatch) -> None:
    current = {"raw": published("first")}
    store = SimpleNamespace(
        redis=SimpleNamespace(get=lambda key: current["raw"]), key=lambda slug, name: f"{slug}:{name}"
    )
    parsed: list[str] = []
    loads = json.loads

    def counted(text: Any, *args: Any, **kwargs: Any) -> Any:
        if text == current["raw"]:
            parsed.append(text)
        return loads(text, *args, **kwargs)

    monkeypatch.setattr(commands.json, "loads", counted)
    barrier = threading.Barrier(len(PARTS) * READERS)
    results: list[dict[str, Any]] = []

    def reader(name: str) -> None:
        barrier.wait()
        results.append(commands.part(cast(Any, store), "parse-proof", name))

    threads = [threading.Thread(target=reader, args=(name,)) for name in PARTS for _ in range(READERS)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert len(parsed) == 1
    assert sorted(results, key=json.dumps) == sorted(
        ({name: [{"id": f"first-{name}"}]} for name in PARTS for _ in range(READERS)), key=json.dumps
    )
    current["raw"] = published("second")
    assert commands.part(cast(Any, store), "parse-proof", "agents") == {"agents": [{"id": "second-agents"}]}
    assert commands.part(cast(Any, store), "parse-proof", "tasks") == {"tasks": [{"id": "second-tasks"}]}
    assert len(parsed) == 2


@pytest.mark.feature("ledger-page-bounded-section-loads")
def test_shared_parses_keep_only_the_newest_published_values(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(commands, "PUBLISHED", {})
    names = [f"ledger-{n}" for n in range(commands.PUBLISHED_KEPT + 1)]
    raw = {f"{name}:published": published(name) for name in names}
    store = SimpleNamespace(redis=SimpleNamespace(get=raw.get), key=lambda slug, name: f"{slug}:{name}")
    for name in names:
        status = commands.shared_published(cast(Any, store), name)["status"]
        assert status["agents"] == [{"id": f"{name}-agents"}]
    assert list(commands.PUBLISHED) == [f"{name}:published" for name in names[1:]]


@pytest.mark.feature("ledger-page-bounded-section-loads")
def test_the_parts_of_one_page_load_fetch_a_large_published_value_once(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(commands, "PUBLISHED", {})
    store: Any = RedisStore(StoreDouble())
    status: dict[str, Any] = {name: [{"id": name}] for name in PARTS}
    commands.publish(store, "sw", {**status, "launch_checks": "x" * 2 * PIECE}, {})
    asked: list[str] = []
    last_all = MemoryRecords._last_all

    async def counted(self: MemoryRecords, keys: list[str], named: int = NAMED) -> tuple[list[Any], bool]:
        asked.extend(key for key in keys if key.startswith(f"{PARTS_ROOT}."))
        time.sleep(0.02)
        return await last_all(self, keys, named)

    monkeypatch.setattr(MemoryRecords, "_last_all", counted)
    for load in range(2):
        with ThreadPoolExecutor(len(PARTS)) as pool:
            assert [*pool.map(lambda name: commands.part(store, "sw", name), PARTS)] == [
                {name: status[name]} for name in PARTS
            ]
        assert len(asked) == len({*asked}) == 3, load


@pytest.mark.feature("ledger-page-bounded-section-loads")
def test_a_part_read_waits_for_a_stuck_one_only_so_long(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(commands, "PUBLISHED_WAIT_S", 0.05)
    stuck, inside = threading.Event(), threading.Event()

    def get(key: str) -> str:
        if not inside.is_set():
            inside.set()
            stuck.wait(30)
        return published("shown")

    store: Any = SimpleNamespace(redis=SimpleNamespace(get=get), key=lambda slug, name: f"{slug}:{name}")
    first = threading.Thread(target=commands.part, args=(store, "stuck-proof", "tasks"))
    first.start()
    try:
        assert inside.wait(30)
        assert commands.part(store, "stuck-proof", "agents") == {"agents": [{"id": "shown-agents"}]}
        assert first.is_alive()
    finally:
        stuck.set()
        first.join()
