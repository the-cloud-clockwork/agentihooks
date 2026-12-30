"""A finished check whose run read GitHub refuses for a rate limit comes again once the limit is over, and nothing asks
GitHub before that; any other refusal still ends the check."""

import time
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any, cast
from unittest.mock import Mock

import pytest
import requests

from scripts import github_app
from scripts.ci_lab import scheduler, webhooks
from scripts.ci_lab.manifests import Actions, FetchRefused, FetchUnanswered
from scripts.events.bus import Consumer
from scripts.events.config import BusConfig
from scripts.events.memory import MemoryBus
from tests.ci_lab.test_gate_head import PICKED, REPO, RUN_LINK, recorded

START = 1_800_000_000
REDELIVERY_S = 30
RUN = {"event": "workflow_dispatch", "display_title": f"Tests of {PICKED} since {'c' * 40}"}


@dataclass
class Refusal:
    """One answer GitHub refuses a request with, and how many seconds later it may be asked again."""

    status: int
    headers: dict[str, str] = field(default_factory=dict[str, str])
    text: str = ""
    wait_s: int = 0


SPENT = {"x-ratelimit-remaining": "0", "x-ratelimit-reset": str(START + 2400)}
LEFT = {"x-ratelimit-remaining": "4999", "x-ratelimit-reset": str(START + 2400)}
LIMITS = {
    "allowance-used-up": Refusal(403, SPENT, "API rate limit exceeded", 2401),
    "retry-time": Refusal(403, {**LEFT, "retry-after": "120"}, "", 120),
    "retry-time-before-reset": Refusal(403, {**SPENT, "retry-after": "90"}, "", 90),
    "secondary-limit": Refusal(403, LEFT, "You have exceeded a secondary rate limit", 60),
    "no-reset-named": Refusal(403, {"x-ratelimit-remaining": "0"}, "", 60),
    "too-many-requests": Refusal(429, {}, "", 60),
    "too-many-requests-reset": Refusal(429, SPENT, "", 2401),
}
FINAL = {
    "forbidden": Refusal(403, LEFT, "Resource not accessible by integration"),
    "not-found": Refusal(404, SPENT, "Not Found"),
}


def answer(status: int, body: Mapping[str, Any], refused: Refusal | None) -> Mock:
    """Return GitHub's answer to one request, the refusal when there is one."""
    said = refused or Refusal(status, LEFT)
    return Mock(status_code=said.status, json=Mock(return_value=dict(body)), headers=said.headers, text=said.text)


@dataclass
class GitHub:
    """GitHub's answers to run reads and token mints at a time the test moves, each refused while its refusal is set."""

    at: float = START
    read: Refusal | None = None
    mint: Refusal | None = None
    reads: int = 0
    mints: int = 0

    def get(self, *_: object, **__: object) -> Mock:
        self.reads += 1
        return answer(200, RUN, self.read)

    def post(self, *_: object, json: dict[str, Any], **__: object) -> Mock:
        self.mints += 1
        granted = {
            "token": "fixture",
            "expires_at": "2099-01-01T00:00:00Z",
            "repositories": [{"full_name": f"acme/{name}"} for name in json["repositories"]],
            "permissions": json["permissions"],
        }
        return answer(201, granted, self.mint)


@pytest.fixture
def github(monkeypatch: pytest.MonkeyPatch) -> GitHub:
    fake = GitHub()
    monkeypatch.setenv("GITHUB_APP_ID", "123")
    monkeypatch.setenv("GITHUB_APP_INSTALLATION_ID", "456")
    monkeypatch.setenv("GITHUB_APP_PRIVATE_KEY", "fixture")
    monkeypatch.setattr(github_app.jwt, "encode", Mock(return_value="signed"))
    monkeypatch.setattr(requests, "get", fake.get)
    monkeypatch.setattr(requests, "post", fake.post)
    monkeypatch.setattr(time, "time", lambda: fake.at)
    return fake


class Lab:
    """The scheduler's inbox on a bus that keeps the time of the fake GitHub."""

    def __init__(self, github: GitHub) -> None:
        self.bus = MemoryBus(BusConfig(backend="memory"), lambda: int(github.at * 1000))
        self.recorded: list[str] = []
        consumer = cast(Consumer, self.bus.lab_heads.consumer("lab", f"{webhooks.HEAD_SUBJECT}.>"))
        self.inbox = scheduler.BusInbox(consumer, timeout_ms=1, observe=self._observe)

    def _observe(self, check: Mapping[str, Any]) -> None:
        self.recorded.append(check["check_run"]["head_sha"])

    def finished(self, repo: str = REPO) -> None:
        """Deliver the passed authority check of a gate run of the repository."""
        event = recorded(repo, details_url=RUN_LINK).event
        assert self.bus.lab_heads.publish(event.type, event)

    def heads(self) -> list[str]:
        """Return the commits one pass takes in."""
        found = [head.event.head for head in self.inbox.heads()]
        self.inbox.confirm()
        return found

    def dropped(self) -> int:
        """Return how many events ran out of deliveries."""
        return len(self.bus.dead.consumer("test", "dead.>").fetch(10, 1))


@pytest.mark.feature("lab-limited-check-waits")
@pytest.mark.parametrize("limit", LIMITS.values(), ids=LIMITS)
@pytest.mark.parametrize("refused", ["read", "mint"])
def test_a_check_refused_for_a_limit_comes_again_after_it_and_nothing_asks_github_before(
    github: GitHub, caplog: pytest.LogCaptureFixture, refused: str, limit: Refusal
) -> None:
    setattr(github, refused, limit)
    lab = Lab(github)
    lab.finished()
    assert lab.heads() == []
    asked = (github.reads, github.mints)
    until = time.strftime("%H:%M:%S UTC", time.gmtime(START + limit.wait_s))
    assert f"waits until {until}: GET actions/runs/71 " in caplog.text
    assert f"answered {limit.status}" in caplog.text
    lab.finished("https://github.com/acme/gears")
    for second in range(REDELIVERY_S, limit.wait_s, REDELIVERY_S):
        github.at = START + second
        assert lab.heads() == []
    github.at = START + limit.wait_s - 1
    assert lab.heads() == []
    assert ((github.reads, github.mints), lab.recorded) == (asked, [])
    setattr(github, refused, None)
    github.at = START + limit.wait_s
    assert lab.heads() == [PICKED, PICKED]
    assert lab.dropped() == 0


@pytest.mark.feature("lab-limited-check-waits")
def test_a_check_outlasts_an_hour_of_limits_that_name_no_time(github: GitHub) -> None:
    github.read = LIMITS["secondary-limit"]
    lab = Lab(github)
    lab.finished()
    taken: list[str] = []
    for second in range(0, 2 * 3600, REDELIVERY_S):
        github.at = START + second
        if second == 3600:
            github.read = None
        taken += lab.heads()
    assert (taken, lab.dropped()) == ([PICKED], 0)


@pytest.mark.feature("lab-limited-check-waits")
@pytest.mark.parametrize("refusal", FINAL.values(), ids=FINAL)
@pytest.mark.parametrize("refused", ["read", "mint"])
def test_a_check_github_refuses_for_any_other_reason_is_ended(
    github: GitHub, caplog: pytest.LogCaptureFixture, refused: str, refusal: Refusal
) -> None:
    setattr(github, refused, refusal)
    lab = Lab(github)
    lab.finished()
    assert lab.heads() == []
    assert "unreadable: FetchRefused: GET actions/runs/71 " in caplog.text
    assert f"answered {refusal.status}" in caplog.text
    setattr(github, refused, None)
    github.at = START + 2 * REDELIVERY_S
    assert (lab.heads(), lab.recorded, lab.dropped()) == ([], [], 0)


@pytest.mark.feature("lab-limited-check-waits")
def test_a_repository_reader_asks_nothing_until_the_limit_it_was_told_is_over(github: GitHub) -> None:
    github.read = LIMITS["allowance-used-up"]
    reader = Actions("acme/widgets", Mock(get_token=Mock(return_value="fixture")))
    for path in ("actions/runs/71", "actions/artifacts/9/zip"):
        with pytest.raises(FetchUnanswered, match="^GET actions/runs/71 answered 403$"):
            reader.archive(path)
    assert github.reads == 1
    github.read, github.at = None, START + 2401
    assert reader.json("actions/runs/71") == RUN
    github.read = FINAL["forbidden"]
    with pytest.raises(FetchRefused) as refused:
        reader.json("actions/runs/71")
    assert type(refused.value) is FetchRefused
