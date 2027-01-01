"""The lab leaves GitHub alone for a while after a read of its gate run raised, and for as long as a rate limit GitHub
named, since a pass every two seconds sent a failed read again at once and forgot every limit."""

import time
from concurrent.futures import wait
from typing import cast
from unittest.mock import Mock

import pytest
import requests

from scripts.ci_lab import github_gate
from scripts.ci_lab.manifests import Actions

pytestmark = pytest.mark.unit

HEAD = "a" * 40
KEY = ("org/repo", HEAD, ("unit",))
OTHER = ("org/repo", "b" * 40, ("unit",))
START = 1_800_000_000.0
PASS_S = 2
PAUSE_S = 15
LIMIT_S = 600


class Clock:
    def __init__(self) -> None:
        self.at = START

    def __call__(self) -> float:
        return self.at


def passed(background: github_gate.Background, *keys: tuple[str, str, tuple[str, ...]]) -> list[dict[str, str] | None]:
    """Ask for each gate run as one scheduler pass does, with every read started before it ended."""
    wait([future for _, future in background.pending.values()])
    return [background(*key) for key in keys]


@pytest.mark.feature("lab-posts-gate-required")
def test_a_read_that_raised_is_not_sent_again_within_fifteen_seconds_and_holds_no_other_run() -> None:
    clock = Clock()
    asked: list[tuple[str, float]] = []

    def reader(repo: str, head: str, names: tuple[str, ...]) -> dict[str, str]:
        asked.append((head, clock.at - START))
        if head == HEAD and len(asked) == 1:
            raise OSError("HTTP 502")
        return {"unit": "success", "_run": "run"}

    background = github_gate.Background(cast("github_gate.Reader", reader), clock=clock)
    assert passed(background, KEY) == [None]
    clock.at = START + PASS_S
    assert passed(background, KEY) == [None]
    for second in (PASS_S, PASS_S + PAUSE_S - 1):
        clock.at = START + second
        assert passed(background, KEY) == [None]
    assert passed(background, OTHER) == [None]
    assert passed(background, KEY, OTHER) == [None, {"unit": "success", "_run": "run"}]
    assert [head for head, _ in asked] == [HEAD, OTHER[1]]
    clock.at = START + PASS_S + PAUSE_S
    assert passed(background, KEY) == [None]
    assert passed(background, KEY) == [{"unit": "success", "_run": "run"}]
    assert asked[-1] == (HEAD, PASS_S + PAUSE_S)


@pytest.mark.feature("lab-posts-gate-required")
def test_no_read_of_any_gate_run_asks_github_while_a_rate_limit_it_named_runs(monkeypatch: pytest.MonkeyPatch) -> None:
    clock = Clock()
    spent = {"x-ratelimit-remaining": "0", "x-ratelimit-reset": str(int(START + LIMIT_S))}
    refused = Mock(status_code=403, headers=spent, text="")
    answered = Mock(status_code=200, headers={}, json=Mock(return_value={"workflow_runs": []}))
    get = Mock(return_value=refused)
    monkeypatch.setattr(requests, "get", get)
    monkeypatch.setattr(time, "time", clock)
    token = Mock(get_token=Mock(return_value="fixture"))
    background = github_gate.Background(github_gate.Reader(lambda repo: Actions(repo, token)), clock=clock)
    assert passed(background, KEY) == [None]
    for second in range(PASS_S, LIMIT_S, PASS_S):
        clock.at = START + second
        assert passed(background, KEY, OTHER) == [None, None]
    wait([future for _, future in background.pending.values()])
    assert get.call_count == 1
    get.return_value = answered
    answers: list[dict[str, str] | None] = []
    for second in range(LIMIT_S + PASS_S, LIMIT_S + 2 * PAUSE_S, PASS_S):
        clock.at = START + second
        answers += passed(background, KEY)
    assert {"unit": "missing"} in answers
