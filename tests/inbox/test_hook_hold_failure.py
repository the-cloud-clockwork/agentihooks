import json
import logging
import os
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts.events.config import BusConfig
from scripts.events.tls_first import mark, remember
from scripts.inbox import hook_records
from scripts.inbox.record_client import GATE
from scripts.storage.errors import StoreGone, StoreSilent

pytestmark = [pytest.mark.unit, pytest.mark.feature("hooks-follow-the-records")]

URL = "nats://private.invalid:4222"
PRIVATE = "private.invalid password-value\nforged hold line"
PREFIX = "nats host hold "


@pytest.fixture
def fail(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Iterator[Callable[[str], None]]:
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path))
    config = BusConfig(backend="nats", url=URL, provision=False, connect_s=0.37)
    monkeypatch.setattr(hook_records, "_settings", lambda: config)
    monkeypatch.setattr(hook_records, "_unanswered", set())
    hook_records._opened.cache_clear()

    def opening(_: BusConfig) -> None:
        raise StoreGone(PRIVATE) from ConnectionRefusedError(PRIVATE)

    def gate(_: str) -> None:
        raise StoreSilent(PRIVATE) from TimeoutError(PRIVATE)

    monkeypatch.setattr(hook_records, "_connected", opening)

    def attempt(step: str) -> None:
        with pytest.raises((StoreGone, StoreSilent)):
            if step == "opening":
                hook_records._opened(URL, "private-login", os.getpid())
            else:
                client = hook_records.Brief(object(), URL, "private-login")
                monkeypatch.setattr(client, "records", SimpleNamespace(get=gate))
                client.get(GATE)

    yield attempt
    hook_records._opened.cache_clear()


@pytest.mark.parametrize("first_step", ["opening", "gate"])
@pytest.mark.parametrize("step", ["opening", "gate"])
def test_a_hold_names_both_failed_processes_once(
    fail: Callable[[str], None],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
    first_step: str,
    step: str,
) -> None:
    caplog.set_level(logging.WARNING)
    monkeypatch.setattr(os, "getpid", lambda: 101)
    monkeypatch.setattr(sys, "argv", ["/bin/agentihooks", PRIVATE])
    fail(first_step)
    fail(first_step)
    assert not [record for record in caplog.records if record.message.startswith(PREFIX)]
    assert not hook_records._recently(URL)
    monkeypatch.setattr(hook_records, "_unanswered", set())
    monkeypatch.setattr(os, "getpid", lambda: 202)
    monkeypatch.setattr(sys, "argv", ["/package/hooks/__main__.py", PRIVATE])
    fail(step)
    fail(step)
    lines = [record.message for record in caplog.records if record.message.startswith(PREFIX)]
    assert len(lines) == 1
    facts = json.loads(lines[0][len(PREFIX) :])
    for key, program, pid, failed in (
        ("current", "hooks", 202, step),
        ("previous", "agentihooks", 101, first_step),
    ):
        assert facts[key] == {
            "program": program,
            "pid": pid,
            "step": failed,
            "budget_s": 0.37 if failed == "opening" else 1.0,
            "error": "ConnectionRefusedError" if failed == "opening" else "TimeoutError",
        }
    assert hook_records._recently(URL)
    assert all(value not in lines[0] for value in ("private", "password", "forged", "\n", "://"))


@pytest.mark.parametrize("body", ["", "broken json", "x" * 2048, '{"program":"password-value"}'])
def test_a_hold_keeps_unknown_legacy_evidence_out_of_its_line(
    fail: Callable[[str], None],
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
    body: str,
) -> None:
    first = f"{URL} gave one hook no answer"
    remember(first)
    mark(first).write_text(body)
    monkeypatch.setattr(sys, "argv", [PRIVATE, PRIVATE])
    fail("gate")
    lines = [record.message for record in caplog.records if record.message.startswith(PREFIX)]
    assert len(lines) == 1
    facts = json.loads(lines[0][len(PREFIX) :])
    assert facts["previous"] == "unknown"
    assert facts["current"]["program"] == "python"
    assert hook_records._recently(URL)
    assert all(value not in lines[0] for value in ("password", "forged", "private", "\n", "://"))
