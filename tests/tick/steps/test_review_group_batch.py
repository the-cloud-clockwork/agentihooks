import json
import os
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from scripts.events.config import BusConfig
from scripts.events.memory import open_bus
from scripts.hub import pulls
from scripts.tick.adapters.fakes import FakeCoordination
from scripts.tick.deadline import Deadline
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
    see, pipeline = redis.see, redis.pipeline

    def direct(*args: Any, alone: bool = True) -> None:
        if alone and args[0] == "HGETALL":
            counts.direct.append(str(args[1]).rsplit(":", 1)[-1])
        see(*args, alone=alone)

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

    monkeypatch.setattr(redis, "see", direct)
    monkeypatch.setattr(redis, "pipeline", batched)
    return counts


@pytest.mark.feature("review-group-supersede")
@pytest.mark.parametrize("close_only", [False, True])
def test_review_groups_batch_only_the_live_supersession_window(
    close_only: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    bus, found, ledger = open_bus(BusConfig()), store(), ClosingLedger()
    history = [group(found, f"history-{i}", 7, state="done") for i in range(120)]
    older, other, missing = group(found, "older"), group(found, "other", 8), group(found, "missing", None)
    newer = group(found, "newer", state="done")
    counts = measure_groups(found.redis, monkeypatch)
    module = review()
    document = doc(*history, older, other, missing, newer)
    if close_only:
        snapshots = open_bus(BusConfig()).state(pulls.BUCKET)
        snapshots.create(pulls.key(f"{REPO}/pull/8"), json.dumps({"state": "merged"}).encode())
        state = module.ReviewState(snapshots, FakeCoordination(), Deadline.after(10))
        actions = module.review_close(bus, SLUG, document, ledger, found, state)
        expected_scoped = {path(older), path(other)}
    else:
        actions = module.review_pass(bus, SLUG, document, ledger, 0, found)
        expected_scoped = {path(older)}
    expected = Counter({"older": 1, "other": 1, "missing": 1, "newer": 1})
    report = {
        "store_hgetall_commands": len(counts.heads()),
        "store_read_requests": len(counts.direct) + len(counts.batches),
        "excluded_commands": ["MULTI", "EXEC", "non-group commands"],
        "direct": counts.direct,
        "batches": counts.batches,
    }
    if folder := os.environ.get("PROOF_REPORT_DIR"):
        destination = Path(folder)
        destination.mkdir(parents=True, exist_ok=True)
        name = "review-close-group-commands.json" if close_only else "review-group-commands.json"
        (destination / name).write_text(json.dumps(report, sort_keys=True))
    assert scoped(ledger) == expected_scoped
    assert len(actions) == len(expected_scoped)
    assert ledger.added == []
    assert Counter(counts.heads()) == expected, report
    assert report["store_read_requests"] == 1, report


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
