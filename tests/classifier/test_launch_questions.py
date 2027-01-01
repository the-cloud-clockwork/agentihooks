"""The two questions of a start ask the gateway alone, inside one limit, and name the rule a start took without it."""

import json
import threading
import time
from collections.abc import Callable, Iterator
from typing import Any
from urllib.error import URLError

import pytest

from hooks.classifier import ClassifierUnavailable, YesNo, api, cli, core, decide, decision_log, down_cache
from hooks.classifier.settings import DEFAULT_MODELS
from scripts.swarm import model_pick, profile_choice
from tests.classifier.fakes import KEY, FakeUrlopen, http_error, ok

LIMIT_S = 2.0
SLACK_S = 0.7
TASK = {"id": "t9", "title": "Repair the count", "difficulty": "M", profile_choice.LEDGER_INTENT: {"phases": []}}
AUTO = {"model": "auto", "effort": "auto"}
PROFILE_RULE = "eng lane default profile engineer"
MODEL_RULE = "band floor opus at medium"
QUESTIONS = {"trivial": YesNo("One line?", true="t", false="f")}
TIMED_OUT = "no answer of the gateway: liquid-d1: timeout, jev-1.13: not asked, the limit was used up"


@pytest.fixture(autouse=True)
def _gateway(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENTIHOOKS_CLASSIFIER_URL", "http://litellm:4000")
    monkeypatch.setenv("AGENTIHOOKS_CLASSIFIER_LITELLM_KEY", KEY)
    for name in ("MODELS", "TIMEOUT_S", "DOWN_TTL_S"):
        monkeypatch.delenv(f"AGENTIHOOKS_CLASSIFIER_{name}", raising=False)
    monkeypatch.setattr(profile_choice, "decide", decide)
    monkeypatch.setattr(model_pick, "decide", decide)


@pytest.fixture
def command_lines(monkeypatch: pytest.MonkeyPatch) -> list[str | None]:
    started: list[str | None] = []

    def backends(harness: str | None) -> list[core.Backend]:
        started.append(harness)
        return []

    monkeypatch.setattr(core, "cli_backends", backends)
    return started


@pytest.fixture
def hanging(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[str]]:
    """A gateway that accepts a question and never answers, whatever socket timeout the caller set."""
    asked: list[str] = []
    released = threading.Event()

    def hang(request: Any, timeout: float | None = None) -> None:
        asked.append(json.loads(request.data)["model"])
        released.wait(10)
        raise TimeoutError

    monkeypatch.setattr(api, "urlopen", hang)
    yield asked
    released.set()


def _start() -> tuple[profile_choice.ProfileDecision, model_pick.ModelPick, float]:
    started = time.monotonic()
    profile = profile_choice.classify("sw", TASK, {})
    picked = model_pick.pick("claude", AUTO, TASK, {})
    return profile, picked, time.monotonic() - started


def _records() -> list[dict[str, Any]]:
    return decision_log.read()


def _fails(error: Exception) -> Callable[..., None]:
    def failing(request: Any, timeout: float | None = None) -> None:
        raise error

    return failing


@pytest.mark.wall_clock
@pytest.mark.feature("start-asks-gateway-alone")
def test_a_gateway_that_hangs_delays_a_start_by_one_limit_and_starts_no_command_line(
    hanging: list[str], command_lines: list[str | None]
) -> None:
    profile, picked, spent = _start()
    assert (profile.profile, profile.source) == ("engineer", "classifier unavailable")
    assert picked == model_pick.ModelPick("opus", "medium", "band")
    assert spent < LIMIT_S + SLACK_S
    assert command_lines == []
    assert hanging == ["liquid-d1"]
    first, second = _records()
    assert (first["rule"], first["rule_reason"]) == (PROFILE_RULE, TIMED_OUT)
    assert second["rule"] == MODEL_RULE
    assert second["rule_reason"].startswith("a start question ran out of time moments ago: liquid-d1: timeout")
    assert TIMED_OUT in profile.responsibility


@pytest.mark.wall_clock
@pytest.mark.feature("start-asks-gateway-alone")
@pytest.mark.parametrize("refusal", [URLError(ConnectionRefusedError()), http_error(503), http_error(403)])
def test_a_gateway_that_refuses_gives_the_start_its_rule_at_once_and_starts_no_command_line(
    monkeypatch: pytest.MonkeyPatch, command_lines: list[str | None], refusal: Exception
) -> None:
    monkeypatch.setattr(api, "urlopen", FakeUrlopen({model: refusal for model in DEFAULT_MODELS}))
    profile, picked, spent = _start()
    assert (profile.profile, picked.source) == ("engineer", "band")
    assert spent < 1
    assert command_lines == []
    first, second = _records()
    assert first["rule_reason"].startswith("no answer of the gateway: liquid-d1: ")
    assert second["rule_reason"].startswith("the gateway is marked down: liquid-d1: ")


@pytest.mark.feature("start-asks-gateway-alone")
def test_an_unset_gateway_is_named_as_the_reason(
    monkeypatch: pytest.MonkeyPatch, command_lines: list[str | None]
) -> None:
    monkeypatch.delenv("AGENTIHOOKS_CLASSIFIER_URL")
    _start()
    assert [record["rule_reason"] for record in _records()] == ["the gateway has no address or key"] * 2
    assert command_lines == []


@pytest.mark.feature("start-asks-gateway-alone")
def test_an_answered_start_uses_the_gateway_and_names_no_rule(
    monkeypatch: pytest.MonkeyPatch, command_lines: list[str | None]
) -> None:
    answers = {
        "responsibility": {"type": "choice", "choice": "qa", "confidence": 0.9},
        "option": {"type": "choice", "choice": "higher", "confidence": 0.9},
    }
    monkeypatch.setattr(api, "urlopen", FakeUrlopen({"liquid-d1": ok({"answers": answers})}))
    profile, picked, _ = _start()
    assert (profile.profile, profile.source) == ("qa", "classifier")
    assert (picked.effort, picked.source) == ("high", "liquid-d1")
    assert all("rule" not in record and "rule_reason" not in record for record in _records())


@pytest.mark.wall_clock
@pytest.mark.feature("start-asks-gateway-alone")
def test_the_limit_holds_for_all_models_together(monkeypatch: pytest.MonkeyPatch) -> None:
    timeouts: list[float] = []

    def slow(request: Any, timeout: float) -> None:
        timeouts.append(timeout)
        time.sleep(1.0)
        raise URLError("refused")

    monkeypatch.setattr(api, "urlopen", slow)
    started = time.monotonic()
    with pytest.raises(ClassifierUnavailable):
        decide("typo", QUESTIONS, purpose="start", fallbacks=(), limit_s=1.2)
    assert time.monotonic() - started < 1.9
    assert timeouts == [1.2, 1.2]
    assert [failure["reason"] for failure in _records()[0]["failures"]] == [
        "liquid-d1: connection error",
        "jev-1.13: timeout",
    ]


@pytest.mark.feature("start-asks-gateway-alone")
def test_a_start_question_out_of_time_leaves_the_gateway_up_for_every_other_purpose(hanging: list[str]) -> None:
    with pytest.raises(ClassifierUnavailable):
        decide("typo", QUESTIONS, purpose="start", fallbacks=(), limit_s=0.1)
    assert not down_cache.is_down(120)
    with pytest.raises(ClassifierUnavailable):
        decide("typo", QUESTIONS, purpose="start", fallbacks=(), limit_s=0.1)
    assert hanging == ["liquid-d1"]
    assert [record["api_down_cached"] for record in _records()] == [False, False]


@pytest.mark.feature("start-asks-gateway-alone")
def test_another_purpose_asks_the_gateway_after_a_start_question_ran_out_of_time(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    down_cache.mark_down([], down_cache.START_LATE)
    fake = FakeUrlopen({"liquid-d1": ok()})
    monkeypatch.setattr(api, "urlopen", fake)
    assert decide("typo", QUESTIONS, purpose="other").source == "liquid-d1"
    with pytest.raises(ClassifierUnavailable):
        decide("typo", QUESTIONS, purpose="start", fallbacks=(), limit_s=0.5)
    assert len(fake.calls) == 1


@pytest.mark.feature("start-asks-gateway-alone")
def test_a_start_question_asks_again_once_its_own_mark_is_over(monkeypatch: pytest.MonkeyPatch) -> None:
    down_cache.mark_down([], down_cache.START_LATE)
    monkeypatch.setattr(core, "START_LATE_TTL_S", 0.0)
    monkeypatch.setattr(api, "urlopen", FakeUrlopen({"liquid-d1": ok()}))
    assert decide("typo", QUESTIONS, purpose="start", fallbacks=(), limit_s=0.5).source == "liquid-d1"


@pytest.mark.feature("start-asks-gateway-alone")
def test_another_purpose_keeps_its_down_mark_and_its_command_line(
    monkeypatch: pytest.MonkeyPatch, command_lines: list[str | None]
) -> None:
    monkeypatch.setattr(api, "urlopen", _fails(TimeoutError()))
    with pytest.raises(ClassifierUnavailable, match="^no decision backend answered$"):
        decide("typo", QUESTIONS, purpose="other", harness="codex")
    assert command_lines == ["codex"]
    assert down_cache.is_down(120)
    assert "rule" not in _records()[0]


@pytest.mark.feature("start-asks-gateway-alone")
def test_stats_prints_how_many_starts_used_the_rule_and_why(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(api, "urlopen", FakeUrlopen({model: http_error(503) for model in DEFAULT_MODELS}))
    profile_choice.classify("sw", TASK, {})
    profile_choice.classify("sw", TASK, {})
    model_pick.pick("claude", AUTO, TASK, {})
    records = _records()
    assert cli.classifier_main(["stats"]) == 0
    printed = json.loads(capsys.readouterr().out)["rule_starts"]
    failed = "liquid-d1: HTTP 503, jev-1.13: HTTP 503"
    assert printed == {
        "profile-pick": {
            "count": 2,
            "last": records[1]["ts"],
            "reasons": {f"no answer of the gateway: {failed}": 1, f"the gateway is marked down: {failed}": 1},
        },
        "model-pick": {
            "count": 1,
            "last": records[2]["ts"],
            "reasons": {f"the gateway is marked down: {failed}": 1},
        },
    }
