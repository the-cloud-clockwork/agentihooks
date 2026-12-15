"""The instruction expiry tick step ends the swarm's culture lines and seat notes through the coordination port and
the host's runtime enforcements and conditions through the host port once their time to live ran out."""

import json
from importlib import import_module
from typing import Any, cast

import pytest

from scripts import ttl
from scripts.swarm import cli
from scripts.tick import registry
from scripts.tick.adapters.fakes import FakeCoordination, FakeHost, fake_tools
from scripts.tick.deadline import Deadline

NOW = ttl.SHIPPED_AT_MS + 30 * ttl.DAY_MS
EFFECTS = frozenset({"coordination", "host"})


def _step() -> Any:
    import_module("scripts.tick.steps.instruction_expiry")
    return {step.name: step for step in registry.steps()}["instruction expiry"]


def _run(answers: dict[str, object], host: object, monkeypatch: pytest.MonkeyPatch) -> tuple[list[str], Any]:
    monkeypatch.setattr(cli, "now_ms", lambda: NOW)
    tools = fake_tools()
    cast(FakeCoordination, tools.coordination).answers.update(answers)
    cast(FakeHost, tools.host).answers["run"] = host
    values = {"tools": tools.for_effects(EFFECTS), "deadline": Deadline.after(5), "slug": "sw", "box": {}}
    lines = _step().call(import_module("scripts.swarm.tick"), values.__getitem__)
    return lines, tools


@pytest.mark.feature("instruction-expiry")
def test_instruction_expiry() -> None:
    """The instruction expiry step registers in group wrapper phases on the slow lane with its feature and ports."""
    found = _step()
    assert (found.group, found.lane, found.feature, found.effects) == (
        "wrapper phases",
        "slow",
        "instruction-expiry",
        EFFECTS,
    )


@pytest.mark.feature("instruction-expiry")
def test_ended_culture_notes_and_runtime_entries_are_expired(monkeypatch: pytest.MonkeyPatch) -> None:
    answers = {"store:culture.expire": ["- old line"], "store:memory.prune": {"eng-1@sw": 2, "master@sw": 1}}
    host = {"enforcements": ["b43047b8"], "conditions": []}
    lines, tools = _run(answers, host, monkeypatch)
    assert lines == [
        "ended 1 culture lines by age",
        "retired 3 seat notes by age or cap",
        "ended 1 runtime enforcements: b43047b8",
    ]
    writes = [call.args for call in tools.coordination.calls if call.operation == "store_write"]
    assert writes == [("culture.expire", ("sw", NOW), {}), ("memory.prune", ("sw", NOW), {"ended": True})]
    assert [call.args for call in tools.host.calls] == [({"job": "instruction expiry", "now_ms": NOW},)]


@pytest.mark.feature("instruction-expiry")
def test_nothing_ended_reports_nothing(monkeypatch: pytest.MonkeyPatch) -> None:
    lines, _ = _run({}, {"enforcements": [], "conditions": []}, monkeypatch)
    assert lines == []


@pytest.mark.feature("instruction-expiry")
def test_the_host_job_deletes_ended_runtime_enforcements_and_conditions() -> None:
    from hooks.context import conditions, enforcement

    store = enforcement._store_path()
    store.parent.mkdir(parents=True, exist_ok=True)
    rows = [
        {"id": "gone", "message": "m", "cadence": 3, "created_at": ttl.iso(NOW - 8 * ttl.DAY_MS)},
        {"id": "live", "message": "m", "cadence": 3, "created_at": ttl.iso(NOW)},
    ]
    store.write_text(json.dumps({"enforcements": rows}))
    directory = conditions.runtime_dir()
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "pre-Bash-gone.sh").write_text("exit 0\n")
    (directory / conditions.TTL_FILE).write_text(json.dumps({"pre-Bash-gone.sh": NOW - 1}))
    assert ttl.expire_local(NOW) == {"enforcements": ["gone"], "conditions": ["pre-Bash-gone.sh"]}
    assert [row["id"] for row in json.loads(store.read_text())["enforcements"]] == ["live"]
