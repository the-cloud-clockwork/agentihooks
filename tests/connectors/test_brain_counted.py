"""The brain is measured the same through its connector as through the adapter: one record per delivery, one feed age."""

import hashlib
import json
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from hooks import config
from hooks.connectors import discovery, lifecycle
from hooks.connectors.contract import Block, Event
from hooks.context import project_cache, task_context
from hooks.memory.api.ingest import Grant
from hooks.observability import consultation
from scripts.gates import brain as gate
from scripts.swarm import metrics_fleet
from scripts.swarm_v2.keyspace import Namespace
from tests.connectors.conftest import Homes, Install
from tests.connectors.fakes import Fake

pytestmark = pytest.mark.unit

SCOPE = Namespace("fixture-installation", "fixture-brain", "fixture-project")
URL = "https://brain.example"
MEMORY = "[Project memory: fixture]\nprivate lesson"
SIGNAL = "private signal"
MISSING = [("task_transition", "missing", "missing"), ("refresh", "missing", "missing")]
Rows = Callable[[], list[dict[str, Any]]]
Served = Callable[..., Fake]


@pytest.fixture(autouse=True)
def rows(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Rows:
    """A swarm task's session with its own agentihooks home; what its records say."""
    monkeypatch.setattr(config, "AGENTIHOOKS_HOME", tmp_path / "agentihooks")
    monkeypatch.setattr(config, "BRAIN_ENABLED", True)
    monkeypatch.setattr(config, "BRAIN_URL", URL)
    monkeypatch.setattr(project_cache, "namespace", lambda: SCOPE)
    monkeypatch.setattr(consultation, "runtime_namespace", lambda: SCOPE)
    monkeypatch.setenv("AGENTIHOOKS_SWARM", "fixture-swarm")
    monkeypatch.setenv("AGENTIHOOKS_SWARM_TASK", "fixture-task")
    bound = gate.bind("fixture-task", {"title": "Fixture", "claim_generation": 1}, SCOPE.brain)
    monkeypatch.setattr(task_context, "binding", lambda *_: bound)

    def read() -> list[dict[str, Any]]:
        grant = Grant("one", SCOPE.brain, frozenset({SCOPE.project}))
        path = config.AGENTIHOOKS_HOME / "brain/consultation.sqlite3"
        return consultation.Metrics(path, SCOPE).events(grant)

    return read


@pytest.fixture
def served(home: Homes, install: Install) -> Served:
    def on(fake: Fake, target: str = "claude") -> Fake:
        install(brain=fake)
        home({"brain": {}}, target=target)
        return fake

    return on


def _outcomes(found: list[dict[str, Any]]) -> list[tuple[str, str, str]]:
    return [(row["purpose"], row["delivery"], row["retrieval"]) for row in found]


@pytest.mark.feature("connector-brain-counted")
def test_a_start_and_a_refresh_through_the_connector_are_one_record_each(served: Served, rows: Rows) -> None:
    fake = served(Fake(every=1))
    fake.says = {"start": [Block(MEMORY), Block(SIGNAL, title="Signals")], "refresh": [Block(SIGNAL)]}
    lifecycle.start("one", "/w")
    assert lifecycle.tool_call({}, "one") == [("connector", SIGNAL)]
    found = rows()
    assert _outcomes(found) == [("task_transition", "delivered", "delivered"), ("refresh", "delivered", "delivered")]
    assert set(found[0]) == consultation.FIELDS["delivery"] | {"id"}
    assert found[0]["pack_bytes"] == len(f"{MEMORY}\n\n[Signals]\n{SIGNAL}".encode())
    assert found[0]["target"] == "claude"
    assert 0 <= found[0]["receipt_age_seconds"] < 60
    assert found[0]["context"] != found[1]["context"]
    assert "private" not in json.dumps(found)
    assert task_context.outcomes() == {"claude": {"delivered": 2}}


@pytest.mark.feature("connector-brain-counted")
def test_a_connector_with_nothing_new_is_deduplicated_only_after_it_told_the_session(
    served: Served, rows: Rows
) -> None:
    fake = served(Fake(every=1))
    lifecycle.start("one", "/w")
    lifecycle.tool_call({}, "one")
    assert _outcomes(rows()) == MISSING
    fake.says = {"start": [Block(MEMORY)]}
    lifecycle.start("one", "/w")
    lifecycle.tool_call({}, "one")
    assert _outcomes(rows())[2:] == [
        ("task_transition", "delivered", "delivered"),
        ("refresh", "deduplicated", "delivered"),
    ]


@pytest.mark.feature("connector-brain-counted")
def test_a_connector_that_fails_is_missing_until_the_session_was_told(served: Served, rows: Rows) -> None:
    def fail(_: Event) -> None:
        raise OSError("private address")

    fake = served(Fake(every=1, does={"start": fail, "refresh": fail}))
    lifecycle.start("one", "/w")
    lifecycle.tool_call({}, "one")
    assert _outcomes(rows()) == MISSING
    fake.does, fake.says = {"refresh": fail}, {"start": [Block(MEMORY)]}
    lifecycle.start("one", "/w")
    lifecycle.tool_call({}, "one")
    assert _outcomes(rows())[2:] == [("task_transition", "delivered", "delivered")]


@pytest.mark.feature("connector-brain-counted")
@pytest.mark.parametrize(
    ("text", "retrieval"),
    [("No project memory yet.", "empty"), (f"{project_cache.UNREACHABLE}; last refreshed today.", "failed")],
)
def test_the_text_of_the_connector_is_classified_as_the_adapters_is(
    served: Served, rows: Rows, text: str, retrieval: str
) -> None:
    served(Fake(says={"start": [Block(f"[Project memory: fixture]\n{text}")]}))
    lifecycle.start("one", "/w")
    assert _outcomes(rows()) == [("task_transition", "delivered", retrieval)]


@pytest.mark.feature("connector-brain-counted")
def test_codex_adds_no_second_record_after_a_tool(served: Served, rows: Rows) -> None:
    served(Fake(every=2), target="codex")
    lifecycle.start("one", "/w")
    for _ in range(3):
        assert task_context.deliver_pending("one", "PostToolUse") is None
        lifecycle.after_tool({}, "one")
    assert _outcomes(rows()) == MISSING


@pytest.mark.feature("connector-brain-counted")
def test_only_a_brain_connector_that_is_on_and_loads_is_counted(
    home: Homes, install: Install, rows: Rows, monkeypatch: pytest.MonkeyPatch
) -> None:
    home({"fake": {}, "brain": {}})
    quiet = Fake(every=1)
    install(fake=Fake(every=1, says={"start": [Block(MEMORY)]}), brain=object())
    lifecycle.start("one", "/w")
    lifecycle.tool_call({}, "one")
    assert rows() == []
    discovery.load.cache_clear()
    install(brain=quiet)
    monkeypatch.setattr(config, "BRAIN_ENABLED", False)
    lifecycle.start("one", "/w")
    assert rows() == []
    monkeypatch.setattr(config, "BRAIN_ENABLED", True)
    lifecycle.start("one", "/w")
    assert _outcomes(rows()) == MISSING[:1]


@pytest.mark.feature("connector-brain-counted")
@pytest.mark.parametrize("failing", ["binding", "_record"])
def test_a_count_that_fails_costs_neither_the_text_nor_the_hook(
    served: Served, rows: Rows, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, failing: str
) -> None:
    def fail(*_: object) -> None:
        raise OSError("private path")

    monkeypatch.setattr(task_context, failing, fail)
    served(Fake(every=1, says={"refresh": [Block(MEMORY)]}))
    assert lifecycle.tool_call({}, "one") == [("connector", MEMORY)]
    assert rows() == []
    assert "consultation metrics unavailable" in caplog.text
    assert "private path" not in caplog.text


def _took(path: Path, at: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{}")
    os.utime(path, (at, at))


@pytest.mark.feature("connector-brain-counted")
@pytest.mark.parametrize("url", [URL, ""])
def test_the_feed_age_is_the_newest_read_of_the_connector_or_the_adapter(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, url: str
) -> None:
    monkeypatch.setattr(config, "BRAIN_URL", url)
    monkeypatch.setattr(config, "BRAIN_SOURCE_PATH", str(tmp_path / "feed"))
    name = hashlib.sha256(json.dumps([url or str(tmp_path / "feed"), "feed"]).encode()).hexdigest()
    kept = config.AGENTIHOOKS_HOME / "brain" / "connector"
    _took(kept / f"{'0' * 64}.json", 9_000)
    assert metrics_fleet.feed_at_ms() == 0
    _took(kept / f"{name}.json", 1_000)
    assert metrics_fleet.feed_at_ms() == 1_000_000
    _took(metrics_fleet.feed_path(), 2_000)
    assert metrics_fleet.feed_at_ms() == 2_000_000
    _took(kept / f"{name}.json", 3_000)
    assert metrics_fleet.feed_at_ms() == 3_000_000
