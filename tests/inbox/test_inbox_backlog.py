from typing import Any

import pytest

from hooks.context import scheduled_prompts
from scripts.feature_checks import inbox_backlog
from scripts.inbox import channel, seen


def test_the_installed_code_gives_a_backlog_as_one_list() -> None:
    assert inbox_backlog.listed()


def test_the_check_fails_on_a_channel_that_pushes_every_item(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(channel, "WHOLE_MAX", 1000)
    assert not inbox_backlog.listed()


def test_the_check_fails_when_an_operator_message_waits_in_the_list(monkeypatch: pytest.MonkeyPatch) -> None:
    def nobody(item: Any) -> bool:
        return False

    monkeypatch.setattr(channel, "from_operator", nobody)
    assert not inbox_backlog.listed()
    assert seen.from_operator is not nobody


def test_the_check_fails_when_a_delivery_runs_the_slow_steps(monkeypatch: pytest.MonkeyPatch) -> None:
    def never(prompt: object) -> bool:
        return False

    monkeypatch.setattr(scheduled_prompts, "queued", never)
    assert not inbox_backlog.listed()


def test_the_check_fails_when_a_typed_prompt_skips_the_slow_steps(monkeypatch: pytest.MonkeyPatch) -> None:
    def always(prompt: object) -> bool:
        return True

    monkeypatch.setattr(scheduled_prompts, "queued", always)
    assert not inbox_backlog.listed()
