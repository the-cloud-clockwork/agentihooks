"""Merge queue admission runs the intent check and the fresh group run check, and reads no review record."""

import argparse
import importlib.util
from typing import Any

import pytest

from scripts.review import gate
from scripts.swarm import queue_exit
from scripts.swarm.store import AgentRecord

URL = "https://github.com/o/r/pull/7"


@pytest.mark.feature("log-only-gates-removed")
def test_queue_admission_runs_intent_then_freshness_and_never_reads_a_review(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[tuple[object, ...]] = []
    monkeypatch.setattr(queue_exit, "require_fresh", lambda url, head: seen.append(("fresh", url, head)))

    def intent(store: Any, args: argparse.Namespace, agent: AgentRecord, head: str) -> None:
        seen.append(("intent", store, args, agent, head))

    store, args = object(), argparse.Namespace(url=URL)
    agent = AgentRecord(name="engineer@a1b2c3-0001", lane="eng", task="t1")
    gate.queue_admit(store, args, agent, "abc", intent)  # pyright: ignore[reportArgumentType]
    gate.queue_admit(store, args, None, "def", intent)  # pyright: ignore[reportArgumentType]
    assert seen == [("intent", store, args, agent, "abc"), ("fresh", URL, "abc"), ("fresh", URL, "def")]
    assert not hasattr(gate, "admit") and not hasattr(gate, "refusal")


@pytest.mark.feature("log-only-gates-removed")
def test_the_review_gate_is_gone_from_the_catalog() -> None:
    from scripts.gates import catalog

    assert "review" not in catalog.defaults()
    assert importlib.util.find_spec("scripts.review.gate") is not None
