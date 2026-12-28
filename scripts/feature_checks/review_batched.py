import json
from collections import Counter
from importlib import import_module
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, Mock, patch

from scripts.events.config import BusConfig
from scripts.events.memory import open_bus
from scripts.hub import pulls
from scripts.swarm import naming
from scripts.tick.adapters.fakes import fake_tools
from scripts.tick.deadline import Deadline

SLUG = naming.proof_slug(
    {"AGENTIHOOKS_AGENT_NAME": naming.build("engineer", "a1b2c3", 1), "AGENTIHOOKS_SWARM_TASK": "t3004"}
)
REPO = "https://github.com/proof/review"


def _document(review: Any, count: int) -> tuple[dict[str, Any], dict[str, dict[str, str]], set[str]]:
    tasks: list[dict[str, Any]] = []
    rows: dict[str, dict[str, str]] = {}
    expected: set[str] = set()
    for head, number, state in [
        ("historical", 99, "done"),
        *[(f"live-{index}", index, "open") for index in range(1, count + 1)],
        ("newer", 1, "done"),
    ]:
        task = review.review_task("mq", {"repository": REPO, "head": head, "number": number}, {"tasks": []})
        task["id"] = task.pop("task")
        tasks.append({**task, "state": state, "claimed_by": ""})
        rows[head] = {"repository": REPO, "head": head, "base": "dev", "number": str(number)}
        if state == "open":
            expected.add(f"tasks/{task['id']}/out_of_scope")
    return {"tasks": tasks, "phases": []}, rows, expected


def _observe(count: int, cap: int) -> tuple[int, bool]:
    review = import_module("scripts.tick.steps.review")
    document, rows, expected = _document(review, count)
    seen: list[str] = []
    pipes: list[Any] = []

    def fields(key: str) -> dict[str, str]:
        head = key.rsplit(":", 1)[-1]
        seen.append(head)
        return rows.get(head, {})

    def pipeline() -> Any:
        pipe: Any = MagicMock()
        keys: list[str] = []

        def execute() -> list[dict[str, str]]:
            return [fields(key) for key in keys]

        pipe.__enter__.return_value = pipe
        pipe.hgetall.side_effect = keys.append
        pipe.execute.side_effect = execute
        pipes.append(pipe)
        return pipe

    def key(*parts: str) -> str:
        return ":".join(parts)

    client = Mock(hgetall=Mock(side_effect=fields), pipeline=Mock(side_effect=pipeline))
    store = SimpleNamespace(
        redis=client, key=key, config=Mock(return_value=SimpleNamespace(state="running", max_review=cap))
    )
    bus = open_bus(BusConfig())
    snapshots = bus.state(pulls.BUCKET)
    for number in range(1, count + 1):
        value = {"state": "open" if number == 1 else "merged"}
        snapshots.create(pulls.key(f"{REPO}/pull/{number}"), json.dumps(value).encode())
    ledger = Mock()
    context = {
        "store": store,
        "slug": SLUG,
        "doc": document,
        "ledger": ledger,
        "tools": fake_tools(),
        "deadline": Deadline.after(10),
    }
    with (
        patch.object(review, "_bus", return_value=bus),
        patch.object(review, "_hub_bus", return_value=bus),
        patch.object(review, "review_pass", wraps=review.review_pass) as full,
    ):
        actions = review._review_pass(SimpleNamespace(now_ms=lambda: 0), context.__getitem__)
    scoped = {operation["path"] for call in ledger._call.call_args_list for operation in call.args[1]}
    wanted = Counter({head: 1 for head in rows if head != "historical"})
    valid = (
        Counter(seen) == wanted
        and scoped == expected
        and len(actions) == count
        and not ledger.add_task.called
        and full.called == (cap > 0)
    )
    return client.hgetall.call_count + sum(pipe.execute.call_count for pipe in pipes), valid


def batched_reads() -> bool:
    observations = [_observe(count, cap) for cap in (1, 0) for count in (1, 8)]
    return all(valid for _, valid in observations) and {requests for requests, _ in observations} == {1}
