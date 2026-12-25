from pathlib import Path

import pytest

from scripts.swarm import capacity, master_pin, quota_notice
from scripts.swarm.store import AgentRecord, SwarmConfig


@pytest.mark.feature("quota-compute-on-a-bounded-cpu-worker")
@pytest.mark.parametrize("master_harness,expected", [("claude", 1), ("codex", 2)])
def test_numeric_capacity_keeps_the_missing_master_reservation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, master_harness: str, expected: int
) -> None:
    config = SwarmConfig(
        "quota",
        str(tmp_path),
        max_eng=2,
        max_ci=0,
        max_plan=0,
        max_review=0,
        lanes={"eng": {"agent": "claude"}, "master": {"agent": master_harness}},
    )
    monkeypatch.setattr(master_pin, "pinned", lambda *args: False)
    observations = [
        capacity.Account("claude", "pool", "OPEN", 1, 90, 90, 3),
        capacity.Account("codex", "other", "OPEN", 0, None, 90, 2),
    ]

    decision = capacity.calculate(config, observations, [], {"eng": 2})

    assert decision["configured"] == {"eng": 2, "ci": 0, "plan": 0, "review": 0}
    assert decision["effective"] == {"eng": expected, "ci": 0, "plan": 0, "review": 0}
    assert decision["placeable"] == {"claude": 2, "codex": 2}
    assert decision["allocation"]["eng"] == {"claude": expected, "codex": 0}
    assert decision["placements"]["eng"] == [
        {"index": index, "harness": "claude", "account": "pool"} for index in range(expected)
    ]
    assert decision["reason"] == "accounts have quota; Claude has 2 free seats and Codex has 2 free seats"


@pytest.mark.feature("quota-compute-on-a-bounded-cpu-worker")
def test_numeric_capacity_keeps_fixed_successor_account_choices(tmp_path: Path) -> None:
    config = SwarmConfig(
        "quota",
        str(tmp_path),
        max_eng=2,
        max_ci=0,
        max_plan=0,
        max_review=0,
        lanes={"master": {"agent": "codex"}},
    )
    observations = [
        capacity.Account("claude", "pool", "OPEN", 0, 90, 90, 3),
        capacity.Account("codex", "other", "OPEN", 0, None, 90, 2),
    ]
    requirements = {"eng": [("claude", "codex"), ("claude",)]}
    allowed = {"eng": {0: {("codex", "other")}, 1: {("claude", "pool")}}}

    decision = capacity.calculate(config, observations, [], {"eng": 2}, requirements, allowed)

    assert decision["effective"] == {"eng": 2, "ci": 0, "plan": 0, "review": 0}
    assert decision["allocation"]["eng"] == {"claude": 1, "codex": 1}
    assert decision["placements"]["eng"] == [
        {"index": 0, "harness": "codex", "account": "other"},
        {"index": 1, "harness": "claude", "account": "pool"},
    ]


@pytest.mark.feature("quota-compute-on-a-bounded-cpu-worker")
def test_numeric_capacity_keeps_running_workers_when_quota_closes(tmp_path: Path) -> None:
    config = SwarmConfig(
        "quota",
        str(tmp_path),
        max_eng=2,
        max_ci=0,
        max_plan=0,
        max_review=0,
        lanes={"master": {"agent": "codex"}},
    )
    workers = [AgentRecord("one", "eng", "one"), AgentRecord("two", "eng", "two")]
    observations = [capacity.Account("claude", "pool", "CLOSED", 2, 0, 0, 0)]

    decision = capacity.calculate(config, observations, workers, {"eng": 1})

    assert decision["effective"] == {"eng": 2, "ci": 0, "plan": 0, "review": 0}
    assert decision["placements"] == {"eng": [], "ci": [], "plan": [], "review": []}
    assert decision["reason"] == "accounts are closed; Claude has 0 free seats and Codex has 0 free seats"


@pytest.mark.feature("quota-compute-on-a-bounded-cpu-worker")
@pytest.mark.parametrize(
    "harness,five,week,expected",
    [
        ("claude", 0, 90, ""),
        ("claude", 90, 2, "handoff"),
        ("claude", 90, 15, "hurry"),
        ("claude", 16, 16, ""),
        ("codex", 0, 90, ""),
        ("codex", None, 15, "hurry"),
        ("codex", None, 2, "handoff"),
    ],
)
def test_numeric_notice_thresholds_keep_the_harness_window_policy(
    harness: str, five: int | None, week: int, expected: str
) -> None:
    assert quota_notice.level({"harness": harness, "five_left": five, "week_left": week}) == expected
