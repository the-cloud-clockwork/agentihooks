import json
import threading
from types import SimpleNamespace
from typing import Any, cast

import pytest

from scripts.swarm import commands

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
