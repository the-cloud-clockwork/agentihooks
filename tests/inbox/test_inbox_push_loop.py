"""The fresh session check that the push loop of the inbox channel outlives a failed pass and ends with its session."""

from typing import Any

import anyio
import pytest

from scripts.feature_checks import inbox_push_loop
from scripts.inbox import channel
from scripts.swarm import fresh_proof


@pytest.mark.feature("inbox-channel-push-survives-failed-pass")
def test_the_registered_check_passes_on_the_installed_loop() -> None:
    assert fresh_proof.CHECKS["inbox-push-survives-failed-pass"] is inbox_push_loop.survives
    assert inbox_push_loop.survives() is True


@pytest.mark.feature("inbox-channel-push-survives-failed-pass")
def test_the_check_fails_when_a_failed_pass_ends_the_loop(monkeypatch: pytest.MonkeyPatch) -> None:
    def ends(text: str) -> None:
        if "push pass failed" in text:
            raise RuntimeError(text)

    monkeypatch.setattr(channel, "_log", ends)
    assert inbox_push_loop.survives() is False


@pytest.mark.feature("inbox-channel-push-survives-failed-pass")
@pytest.mark.parametrize("missed", [anyio.ClosedResourceError, anyio.BrokenResourceError])
def test_the_check_fails_when_the_loop_goes_on_over_an_ended_session(
    monkeypatch: pytest.MonkeyPatch, missed: type[Exception]
) -> None:
    deliver = channel._deliver

    async def hidden(*args: Any) -> None:
        try:
            await deliver(*args)
        except missed as error:
            raise ValueError("the loop takes this for a failed pass") from error

    monkeypatch.setattr(channel, "_deliver", hidden)
    monkeypatch.setattr(inbox_push_loop, "LIMIT_S", 0.2)
    assert inbox_push_loop.survives() is False


@pytest.mark.feature("inbox-channel-push-survives-failed-pass")
def test_the_check_fails_when_nothing_is_pushed_after_the_failed_pass(monkeypatch: pytest.MonkeyPatch) -> None:
    deliver, passes = channel._deliver, list[int]()

    async def silent(*args: Any) -> None:
        passes.append(1)
        if len(passes) == 1:
            await deliver(*args)

    monkeypatch.setattr(channel, "_deliver", silent)
    monkeypatch.setattr(inbox_push_loop, "LIMIT_S", 0.2)
    assert inbox_push_loop.survives() is False
    assert len(passes) > 1
