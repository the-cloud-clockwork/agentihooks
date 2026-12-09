import json
import os
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from scripts.events.config import BusConfig
from scripts.events.memory import open_bus
from tests.review.fakes import store
from tests.tick.steps.test_review_close import ClosingLedger, scoped
from tests.tick.steps.test_review_group_supersede import group, path
from tests.tick.steps.test_review_queue import REPO, SLUG, doc, publish, review

pytestmark = [pytest.mark.unit, pytest.mark.feature("review-group-supersede")]


@dataclass
class GroupCommands:
    direct: list[str] = field(default_factory=list)
    batches: list[list[str]] = field(default_factory=list)

    def heads(self) -> list[str]:
        return self.direct + [head for batch in self.batches for head in batch]


def measure_groups(redis: Any, monkeypatch: pytest.MonkeyPatch) -> GroupCommands:
    counts = GroupCommands()
    execute_command, pipeline = redis.execute_command, redis.pipeline

    def direct(*args: Any, **kwargs: Any) -> Any:
        if args[0] == "HGETALL":
            counts.direct.append(str(args[1]).rsplit(":", 1)[-1])
        return execute_command(*args, **kwargs)

    def batched(*args: Any, **kwargs: Any) -> Any:
        pipe = pipeline(*args, **kwargs)
        execute = pipe.execute

        def measured(*args: Any, **kwargs: Any) -> Any:
            heads = [str(command[1]).rsplit(":", 1)[-1] for command, _ in pipe.command_stack if command[0] == "HGETALL"]
            if heads:
                counts.batches.append(heads)
            return execute(*args, **kwargs)

        monkeypatch.setattr(pipe, "execute", measured)
        return pipe

    monkeypatch.setattr(redis, "execute_command", direct)
    monkeypatch.setattr(redis, "pipeline", batched)
    return counts


@pytest.mark.feature("review-group-supersede")
def test_review_groups_batch_only_the_live_supersession_window(monkeypatch: pytest.MonkeyPatch) -> None:
    bus, found, ledger = open_bus(BusConfig()), store(), ClosingLedger()
    history = [group(found, f"history-{i}", 7, state="done") for i in range(120)]
    older, other, missing = group(found, "older"), group(found, "other", 8), group(found, "missing", None)
    newer = group(found, "newer", state="done")
    counts = measure_groups(found.redis, monkeypatch)
    actions = review().review_pass(bus, SLUG, doc(*history, older, other, missing, newer), ledger, 0, found)
    expected = Counter({"older": 1, "other": 1, "missing": 1, "newer": 1})
    report = {
        "group_hgetall_commands": len(counts.heads()),
        "group_read_round_trips": len(counts.direct) + len(counts.batches),
        "excluded_commands": ["MULTI", "EXEC", "non-group commands"],
        "direct": counts.direct,
        "batches": counts.batches,
    }
    if folder := os.environ.get("PROOF_REPORT_DIR"):
        destination = Path(folder)
        destination.mkdir(parents=True, exist_ok=True)
        (destination / "review-group-commands.json").write_text(json.dumps(report, sort_keys=True))
    assert scoped(ledger) == {path(older)}
    assert len(actions) == 1
    assert Counter(counts.heads()) == expected, report
    assert report["group_read_round_trips"] == 1, report


@pytest.mark.feature("review-group-supersede")
@pytest.mark.parametrize("kind", ["pull.merged", "pull.closed"])
def test_terminal_cleanup_uses_the_shared_group_batch(kind: str, monkeypatch: pytest.MonkeyPatch) -> None:
    bus, found, ledger = open_bus(BusConfig()), store(), ClosingLedger()
    rows = [group(found, "older"), group(found, "other", 8), group(found, "missing", None)]
    publish(bus, kind, {"url": f"{REPO}/pull/999"})
    counts = measure_groups(found.redis, monkeypatch)
    assert review().review_pass(bus, SLUG, doc(*rows), ledger, 0, found) == []
    assert ledger.writes == []
    assert counts.direct == []
    assert counts.batches == [["older", "other", "missing"]]
