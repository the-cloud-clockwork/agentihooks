import json
from typing import Any


def skips_a_quiet_or_paused_head_in_one_test(scheduler: Any, waiting: dict[str, str], now_ms: int) -> list[str]:
    ready: list[str] = []
    for name, raw in waiting.items():
        held = json.loads(raw)
        # ruleid: lab-release-skips-a-quiet-head-unasked
        if now_ms - held["since"] < scheduler.quiet or scheduler.paused(held):
            continue
        ready.append(name)
    return ready


def skips_a_quiet_head_in_a_test_of_its_own(scheduler: Any, waiting: dict[str, str], now_ms: int) -> list[str]:
    ready: list[str] = []
    for name, raw in waiting.items():
        held = json.loads(raw)
        if scheduler.paused(held):
            continue
        # ruleid: lab-release-skips-a-quiet-head-unasked
        if now_ms - held["since"] < scheduler.quiet:
            continue
        ready.append(name)
    return ready


def asks_ahead_for_a_quiet_head_before_it_moves_on(scheduler: Any, waiting: dict[str, str], now_ms: int) -> list[str]:
    ready: list[str] = []
    for name, raw in waiting.items():
        held = json.loads(raw)
        if scheduler.paused(held):
            continue
        # ok: lab-release-skips-a-quiet-head-unasked
        if now_ms - held["since"] < scheduler.quiet:
            scheduler.ahead(held)
            continue
        ready.append(name)
    return ready


def keeps_a_quiet_head_for_the_ask_ahead_of_the_pass(
    scheduler: Any, waiting: dict[str, str], now_ms: int
) -> tuple[list[str], list[str]]:
    windowed: list[str] = []
    ready: list[str] = []
    for name, raw in waiting.items():
        held = json.loads(raw)
        if scheduler.paused(held):
            continue
        # ok: lab-release-skips-a-quiet-head-unasked
        if now_ms - held["since"] < scheduler.quiet:
            windowed.append(name)
        else:
            ready.append(name)
    return windowed, ready


def skips_only_a_paused_head(scheduler: Any, waiting: dict[str, str]) -> list[str]:
    ready: list[str] = []
    for name, raw in waiting.items():
        held = json.loads(raw)
        # ok: lab-release-skips-a-quiet-head-unasked
        if scheduler.paused(held):
            continue
        ready.append(name)
    return ready
