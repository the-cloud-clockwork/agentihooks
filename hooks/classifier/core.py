from __future__ import annotations

import time
from collections.abc import Sequence
from dataclasses import replace
from queue import Empty, SimpleQueue
from threading import Thread
from typing import Any, Protocol

from hooks.classifier import decision_log, down_cache
from hooks.classifier.api import DecisionsApiBackend
from hooks.classifier.errors import BackendFailure, ClassifierError, ClassifierRequestError, ClassifierUnavailable
from hooks.classifier.fallbacks import cli_backends
from hooks.classifier.questions import validate
from hooks.classifier.result import DecisionRequest, DecisionResult
from hooks.classifier.settings import (
    MODEL_CONTEXT_TOKENS,
    START_LATE_TTL_S,
    Settings,
    api_configured,
    budget,
    load,
)


class Backend(Protocol):
    name: str

    def decide(self, request: DecisionRequest) -> DecisionResult: ...


def api_backends(request: DecisionRequest, settings: Settings, limit_s: float | None = None) -> list[Backend]:
    needed = request.estimated_tokens()
    timeout_s = budget(settings, needed)
    if limit_s is not None:
        timeout_s = min(timeout_s, limit_s)
    return [
        DecisionsApiBackend(model, settings.url, timeout_s)
        for model in settings.models
        if MODEL_CONTEXT_TOKENS.get(model, needed) >= needed
    ]


def _mark_in_force(settings: Settings, limit_s: float | None) -> str | None:
    """The down mark this question obeys: the gateway's own, or for a limited question the one a late answer left."""
    if not api_configured(settings):
        return None
    if down_cache.is_down(settings.down_ttl_s):
        return down_cache.API_DOWN
    if limit_s is not None and down_cache.is_down(START_LATE_TTL_S, down_cache.START_LATE):
        return down_cache.START_LATE
    return None


def _decide_by(backend: Backend, request: DecisionRequest, deadline: float) -> DecisionResult:
    """The backend's answer by the deadline; the call runs in a thread, since a socket timeout bounds one step only."""
    left = deadline - time.monotonic()
    if left <= 0:
        raise BackendFailure(f"{backend.name}: not asked, the limit was used up")
    outcomes: SimpleQueue[DecisionResult | ClassifierError] = SimpleQueue()

    def ask() -> None:
        try:
            outcomes.put(backend.decide(request))
        except ClassifierError as failure:
            outcomes.put(failure)

    Thread(target=ask, daemon=True).start()
    try:
        outcome = outcomes.get(timeout=left)
    except Empty:
        raise BackendFailure(f"{backend.name}: timeout") from None
    if isinstance(outcome, ClassifierError):
        raise outcome
    return outcome


def _ask_api(
    request: DecisionRequest,
    settings: Settings,
    failures: list[dict[str, str]],
    mark: str | None,
    limit_s: float | None,
) -> DecisionResult | None:
    if not api_configured(settings):
        return None
    if mark is not None:
        failures.extend(down_cache.failures(mark))
        return None
    deadline = None if limit_s is None else time.monotonic() + limit_s
    backends = api_backends(request, settings, limit_s)
    for backend in backends:
        try:
            return backend.decide(request) if deadline is None else _decide_by(backend, request, deadline)
        except BackendFailure as failure:
            failures.append(decision_log.failure_record(backend.name, failure))
        except ClassifierRequestError as failure:
            failures.append(decision_log.failure_record(backend.name, failure))
            raise
    if deadline is not None and time.monotonic() >= deadline:
        down_cache.mark_down(failures, down_cache.START_LATE)
    elif len(backends) == len(settings.models):
        down_cache.mark_down(failures)
    return None


def _rule_reason(settings: Settings, mark: str | None, failures: list[dict[str, str]]) -> str:
    if not api_configured(settings):
        return "the gateway has no address or key"
    if not failures and mark is None:
        return "the question is too long for every model"
    cause = "no answer of the gateway"
    if mark == down_cache.API_DOWN:
        cause = "the gateway is marked down"
    elif mark == down_cache.START_LATE:
        cause = "a start question ran out of time moments ago"
    return f"{cause}: {', '.join(failure['reason'] for failure in failures)}"


def _ask_fallbacks(
    request: DecisionRequest, fallbacks: Sequence[Backend], failures: list[dict[str, str]]
) -> DecisionResult | None:
    for backend in fallbacks:
        try:
            return backend.decide(request)
        except BackendFailure as failure:
            failures.append(decision_log.failure_record(getattr(backend, "model", backend.name), failure))
    return None


def decide(
    state: object,
    questions: dict[str, Any],
    *,
    purpose: str,
    harness: str | None = None,
    fallbacks: Sequence[Backend] | None = None,
    limit_s: float | None = None,
    rule: str | None = None,
) -> DecisionResult:
    """Ask the gateway, then the fallbacks. limit_s bounds all gateway models together; rule names what the caller does
    without an answer, and the decision record then says so with the reason."""
    validate(questions)
    request = DecisionRequest(state, questions)
    settings = load()
    mark = _mark_in_force(settings, limit_s)
    failures: list[dict[str, str]] = []
    result = None
    used: dict[str, str] = {}
    started = time.monotonic()
    try:
        result = _ask_api(request, settings, failures, mark, limit_s)
        if result is None:
            result = _ask_fallbacks(request, cli_backends(harness) if fallbacks is None else fallbacks, failures)
        if result is None and rule is not None:
            used = {"rule": rule, "rule_reason": _rule_reason(settings, mark, failures)}
    finally:
        latency_ms = int((time.monotonic() - started) * 1000)
        decision_log.append(purpose, state, result, latency_ms, failures, mark == down_cache.API_DOWN, used)
    if result is None:
        reason = f": {used['rule_reason']}" if used else ""
        raise ClassifierUnavailable(f"no decision backend answered{reason}")
    return replace(result, latency_ms=latency_ms)
