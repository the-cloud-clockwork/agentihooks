import hashlib
import json
import random
import time
import warnings
from typing import Any

import pytest

from scripts.swarm import freeze, stage_detector, stages

pytestmark = pytest.mark.unit
M = 60_000
H = 60 * M
NOW = 1_800_000_000_000
WINDOW = 4 * H
REPORT_CPU_S = 10.0
FULL_SCAN_DIGEST = "12d138dece1c39591b9ce980799011587fa3d9dcad38215534c5dafbad10d756"
Row = dict[str, Any]


def event(kind: str, target: str, ts_ms: int, by: str = "swarm", cleared: list[str] | None = None) -> Row:
    payload = json.dumps({"cleared": cleared}) if cleared else ""
    return {"kind": kind, "target": target, "ts_ms": ts_ms, "by": by, "payload": payload}


def step(kind: str, task: str, ts_ms: int, agent: str = "") -> Row:
    return {"kind": kind, "task": task, "ts_ms": ts_ms, "agent": agent, "harness": "claude"}


def rows(**found: list[Row]) -> dict[str, list[Row]]:
    return {name: found.get(name, []) for name in stages.SOURCES}


def mixed(seed: int) -> tuple[dict[str, list[Row]], Row]:
    draw = random.Random(seed)
    phases: list[Row] = [{"id": "p0"}, {"id": "p1", "depends_on": ["p0"]}, {"id": "p2", "depends_on": ["p0", "p1"]}]
    tasks: list[Row] = [
        {
            "id": f"t{index}",
            "state": draw.choice(["open", "open", "claimed", "done"]),
            "lane": draw.choice(["eng", "ci"]),
            "kind": draw.choice(["code", "ops"]),
            "phase": draw.choice(["p0", "p1", "p2"]),
            "depends_on": [f"t{other}" for other in draw.sample(range(40), draw.randrange(3)) if other != index],
        }
        for index in range(40)
    ]
    names = [task["id"] for task in tasks]
    nodes = [*(f"tasks/{name}" for name in names), "phases/p0", "phases/p1", "phases/p2"]
    focuses = ["tasks/t1", "phases/p1", "phases/p2", "lane:ci", "kind:ops"]

    def at() -> int:
        return NOW - draw.randrange(1, 60) * 10 * M

    plain = [*stages.READY, *stages.PHASE_OPENS, stages.DONE, stages.CHECKED, "review round"]
    events = [event(draw.choice(plain), draw.choice(nodes), at()) for _ in range(160)]
    events += [event(stages.FOCUSED, draw.choice(focuses), at()) for _ in range(4)]
    events += [
        event(stages.UNFROZEN, draw.choice(focuses), at(), cleared=draw.choice([None, draw.sample(focuses, 2)]))
        for _ in range(4)
    ]
    events += [event(stages.JOINED, "", at(), by=f"e{draw.randrange(12)}") for _ in range(30)]
    claimed = [*draw.sample(names, 14), "gone"]
    agents = [step("claim", name, at()) for name in claimed]
    kinds = ["spawn", "spawn", "retire", "launch_failed", "launch_waiting"]
    agents += [step(draw.choice(kinds), draw.choice(claimed), at(), agent=f"e{draw.randrange(12)}") for _ in range(70)]
    moves = ["pull_request_opened", "review_round", "intent_failed", "intent_passed", "merge_queued", "merge"]
    deliveries = [step(draw.choice(moves), draw.choice(names), at()) for _ in range(60)]
    for found in (events, agents, deliveries):
        draw.shuffle(found)
    freezes = [{"verb": "focus", "target": "phases/p1", "by": freeze.OPERATOR}] if seed % 2 else []
    doc: Row = {"tasks": tasks, "phases": phases, "freezes": freezes}
    return rows(ledger_events=events, agent_events=agents, delivery_events=deliveries), doc


def opened(mark: stages.Mark, task: Row, claim: stages.Claim) -> bool:
    chain = freeze.ancestry(task, claim.graph)
    phase: Row = next((row for row in claim.doc["phases"] if row["id"] == task.get("phase")), {})
    kind, target = mark.event["kind"], mark.event["target"]

    def covered(targets: Any) -> bool:
        return any(freeze.covers(name, task, chain) for name in targets)

    if kind == stages.UNFROZEN:
        return (covered(mark.cleared) or bool(mark.released)) and (not mark.focus or covered(mark.focus))
    return (
        (kind in stages.READY and target == chain[0])
        or (kind == stages.DONE and target in [f"tasks/{name}" for name in task.get("depends_on") or []])
        or (kind == stages.CHECKED and target in [f"phases/{name}" for name in phase.get("depends_on") or []])
        or (kind in stages.PHASE_OPENS and bool(phase) and target == f"phases/{phase['id']}")
        or (kind == stages.FOCUSED and covered([target]))
    )


def scanned(source: dict[str, list[Row]], task: Row, claim: stages.Claim, before: float) -> float | None:
    marks = stages.history(source["ledger_events"])
    return max((mark.at for mark in marks if mark.at <= before and opened(mark, task, claim)), default=None)


@pytest.mark.feature("stage-timeline-walk-cost")
@pytest.mark.parametrize("seed", range(12))
def test_each_task_starts_at_the_newest_mark_a_full_scan_finds(seed: int) -> None:
    source, doc = mixed(seed)
    claim = stages.claimable(doc, "")
    by_id: dict[str, Row] = {task["id"]: task for task in doc["tasks"]}
    claims: dict[str, int] = {}
    for row in source["agent_events"]:
        if row["kind"] == "claim":
            claims[row["task"]] = min(row["ts_ms"], claims.get(row["task"], NOW))
    expected: dict[str, float] = {}
    for name in [*claims, *(name for name, task in by_id.items() if name not in claims and claim(task))]:
        before = claims.get(name, NOW)
        found = scanned(source, by_id.get(name, {"id": name}), claim, before)
        if found is not None or name in claims:
            expected[name] = before if found is None else found
    walked = stages.timelines(source, doc["tasks"], NOW, claim)
    assert {timeline.task: timeline.start for timeline in walked} == expected


@pytest.mark.feature("stage-timeline-walk-cost")
@pytest.mark.parametrize("seed", range(12))
def test_a_timeline_is_the_one_its_own_rows_give(seed: int) -> None:
    source, doc = mixed(seed)
    claim = stages.claimable(doc, "")
    walked = stages.timelines(source, doc["tasks"], NOW, claim)
    assert walked
    for timeline in walked:
        own = {
            **source,
            "agent_events": [row for row in source["agent_events"] if row["task"] == timeline.task],
            "delivery_events": [row for row in source["delivery_events"] if row["task"] == timeline.task],
        }
        alone = stages.timelines(own, doc["tasks"], NOW, claim)
        assert next(found for found in alone if found.task == timeline.task) == timeline


def launches(source: dict[str, list[Row]], timeline: stages.Timeline) -> list[stages.Span]:
    mine = [row for row in source["agent_events"] if row["task"] == timeline.task]
    stops = {row["agent"]: row["ts_ms"] for row in mine if row["kind"] == "retire"}
    other = {row["agent"] for row in mine if row["kind"] in ("launch_failed", "launch_waiting")}
    found: list[stages.Span] = []
    for row in mine:
        if row["kind"] != "spawn" or row["agent"] in other:
            continue
        stop = min(stops.get(row["agent"], timeline.end), timeline.end)
        joins = [
            join["ts_ms"]
            for join in source["ledger_events"]
            if (join["kind"], join["by"]) == (stages.JOINED, row["agent"]) and join["ts_ms"] >= row["ts_ms"]
        ]
        found.append(stages.Span("launch", row["ts_ms"], min([stop, *joins]), row["harness"]))
    return found


@pytest.mark.feature("stage-timeline-walk-cost")
def test_each_launch_ends_at_the_join_a_full_scan_finds() -> None:
    joined = 0
    for seed in range(12):
        source, doc = mixed(seed)
        for timeline in stages.timelines(source, doc["tasks"], NOW, stages.claimable(doc, "")):
            expected = launches(source, timeline)
            assert [span for span in timeline.overlays if span.stage == "launch"] == expected
            joins = {row["ts_ms"] for row in source["ledger_events"] if row["kind"] == stages.JOINED}
            joined += sum(span.end in joins and span.end < timeline.end for span in expected)
    assert joined


def live_size() -> tuple[dict[str, list[Row]], Row]:
    tasks: list[Row] = [
        {
            "id": f"t{index}",
            "state": "open" if index < 2175 else "done" if index < 11549 else "claimed",
            "lane": "eng",
            "phase": f"p{index % 40}",
            "depends_on": [f"t{2175 + index % 9000}"] if index % 3 else [],
        }
        for index in range(11588)
    ]
    kinds = ("added", "task claimed", "task done", "task parked", "review round")
    events = [
        event(kinds[index % 5], f"tasks/t{index * 7 % len(tasks)}", NOW - (index % 1400) * M, by=f"e{index % 100}")
        for index in range(14365)
    ]
    for index in range(20):
        events.append(event(stages.FOCUSED, f"phases/p{index}", NOW - (1400 - index * 60) * M))
        events.append(event(stages.UNFROZEN, f"phases/p{index}", NOW - (1370 - index * 60) * M))
    held = [f"t{2175 + index * 6}" for index in range(1441)]
    agents = [step("claim", name, NOW - (index % 1300 + 60) * M) for index, name in enumerate(held)]
    agents += [
        step(("spawn", "retire")[index % 2], held[index // 2 % 1441], NOW - (index % 1300) * M, f"e{index // 2}")
        for index in range(10796)
    ]
    moves = ("pull_request_opened", "review_round", "merge")
    deliveries = [step(moves[index % 3], held[index % 1441], NOW - (index % 900) * M) for index in range(4322)]
    doc: Row = {"tasks": tasks, "phases": [{"id": f"p{index}"} for index in range(40)]}
    return rows(ledger_events=events, agent_events=agents, delivery_events=deliveries), doc


@pytest.mark.feature("stage-timeline-walk-cost")
def test_a_report_at_the_live_size_takes_seconds_of_processor() -> None:
    source, doc = live_size()
    claim = stages.claimable(doc, "", {"eng": 20})
    begun = time.process_time()
    found = stage_detector.report(source, doc["tasks"], NOW, WINDOW, claim)
    spent = time.process_time() - begun
    digest = hashlib.sha256(json.dumps(found, sort_keys=True).encode()).hexdigest()
    warnings.warn(f"stage report cpu_s={spent:.2f} digest={digest} total_s={found['total']}", stacklevel=1)
    assert digest == FULL_SCAN_DIGEST
    assert spent < REPORT_CPU_S
