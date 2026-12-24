from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from scripts.swarm import freeze
from scripts.swarm.health import merge_stall, night_watch
from scripts.swarm.store import RedisStore, SwarmConfig

pytestmark = pytest.mark.unit


def test_night_watch_read_count_ignores_unrelated_freeze_history(monkeypatch: pytest.MonkeyPatch) -> None:
    import fakeredis

    store = RedisStore(fakeredis.FakeRedis(decode_responses=True))
    store.create(SwarmConfig("watch", "/repo", max_eng=1, max_ci=0))
    store.update("watch", state="running")
    tasks = [
        {"id": str(index), "title": str(index), "state": "open", "lane": "eng", "kind": "code"} for index in range(32)
    ]
    focused = {"id": "focused", "title": "Focused work", "state": "blocked", "lane": "eng", "kind": "code"}
    doc = {
        "phases": [],
        "tasks": [*tasks, focused],
        "freezes": [
            *({"verb": "freeze", "target": f"tasks/old{index}"} for index in range(100)),
            {"verb": "focus", "target": "tasks/focused", "by": "operator"},
        ],
    }
    named = Mock(wraps=freeze._named)
    monkeypatch.setattr(freeze, "_named", named)
    monkeypatch.setattr(merge_stall, "findings", lambda *args: [])
    watch = night_watch.Watch(
        store, "watch", SimpleNamespace(), SimpleNamespace(live_names=lambda: set()), doc, 1_000, False, lambda: []
    )

    assert night_watch.run(watch) == []
    assert night_watch.read(store, "watch") == {"at": 1_000, night_watch.SEAT: {"since": 1_000}, "generation": 1}
    reads = [args.args[1] for args in named.call_args_list]
    assert set(reads) <= {"tasks/focused"} and len(reads) <= len(tasks)
