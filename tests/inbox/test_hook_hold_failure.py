import json
import os
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts.events.config import BusConfig
from scripts.events.tls_first import mark, remember
from scripts.inbox import hook_records
from scripts.inbox.record_client import GATE
from scripts.storage.errors import StoreGone, StoreSilent

pytestmark = pytest.mark.unit

URL = "nats://private.invalid:4222"
PRIVATE = "private.invalid password-value\nforged hold line"
PREFIX = "nats host hold "


@pytest.fixture
def hold_lines(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Callable[[], list[str]]:
    from hooks import common

    path = tmp_path / "holds.log"
    monkeypatch.setattr(common, "LOG_FILE", str(path))
    monkeypatch.setattr(common, "LOG_ENABLED", True)

    def read() -> list[str]:
        if not path.exists():
            return []
        return [json.loads(line)["message"] for line in path.read_text().splitlines()]

    return read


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
    monkeypatch.setattr(hook_records, "Answering", lambda *args, **kwargs: SimpleNamespace(get=gate))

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


@pytest.mark.feature("hooks-follow-the-records")
@pytest.mark.parametrize("first_step", ["opening", "gate"])
@pytest.mark.parametrize("step", ["opening", "gate"])
def test_a_hold_names_both_failed_processes_once(
    fail: Callable[[str], None],
    monkeypatch: pytest.MonkeyPatch,
    hold_lines: Callable[[], list[str]],
    first_step: str,
    step: str,
) -> None:
    monkeypatch.setattr(os, "getpid", lambda: 101)
    monkeypatch.setattr(sys, "argv", ["/bin/agentihooks", PRIVATE])
    fail(first_step)
    fail(first_step)
    assert not hold_lines()
    assert not hook_records._recently(URL)
    monkeypatch.setattr(hook_records, "_unanswered", set())
    monkeypatch.setattr(os, "getpid", lambda: 202)
    monkeypatch.setattr(sys, "argv", ["/package/hooks/__main__.py", PRIVATE])
    fail(step)
    fail(step)
    lines = hold_lines()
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
    assert 0 <= facts["previous_age_s"] < hook_records.SILENT_S
    assert hook_records._recently(URL)
    assert all(value not in lines[0] for value in ("private", "password", "forged", "\n", "://"))


@pytest.mark.feature("hooks-follow-the-records")
@pytest.mark.parametrize("body", ["", "broken json", "x" * 2048, '{"program":"password-value"}'])
def test_a_hold_keeps_unknown_legacy_evidence_out_of_its_line(
    fail: Callable[[str], None],
    hold_lines: Callable[[], list[str]],
    monkeypatch: pytest.MonkeyPatch,
    body: str,
) -> None:
    first = f"{URL} gave one hook no answer"
    remember(first)
    mark(first).write_text(body)
    monkeypatch.setattr(sys, "argv", [PRIVATE, PRIVATE])
    fail("gate")
    lines = hold_lines()
    assert len(lines) == 1
    facts = json.loads(lines[0][len(PREFIX) :])
    assert facts["previous"] == "unknown"
    assert facts["current"]["program"] == "python"
    assert 0 <= facts["previous_age_s"] < hook_records.SILENT_S
    assert hook_records._recently(URL)
    assert all(value not in lines[0] for value in ("password", "forged", "private", "\n", "://"))


@pytest.mark.feature("hooks-follow-the-records")
def test_the_first_failure_evidence_write_has_a_measured_cost(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from statistics import median

    from scripts.inbox.hold_failure import describe, keep

    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path))
    first = f"{URL} gave one hook no answer"
    failure = describe("opening", 0.5, ConnectionRefusedError(PRIVATE))
    remember(first)
    metrics: dict[str, float] = {}
    for name, operation in (
        ("existing_mark", lambda: remember(first)),
        ("extra_evidence_write", lambda: keep(first, failure)),
    ):
        costs: list[int] = []
        for _ in range(200):
            begun = time.perf_counter_ns()
            operation()
            costs.append(time.perf_counter_ns() - begun)
        metrics[f"{name}_median_us"] = median(costs) / 1000
        metrics[f"{name}_p95_us"] = sorted(costs)[189] / 1000
    evidence = Path(os.environ.get("CI_LEG_EVIDENCE", str(tmp_path)))
    evidence.mkdir(parents=True, exist_ok=True)
    (evidence / "hook-hold-write-cost.json").write_text(json.dumps(metrics))
    assert json.loads(mark(first).read_text()) == failure
    assert mark(first).stat().st_size < 1024


@pytest.mark.feature("hooks-follow-the-records")
@pytest.mark.wall_clock
def test_a_failed_evidence_write_preserves_the_hook_failure_and_hold(
    fail: Callable[[str], None], monkeypatch: pytest.MonkeyPatch, hold_lines: Callable[[], list[str]]
) -> None:
    original = Path.write_text

    def refused(
        path: Path, data: str, encoding: str | None = None, errors: str | None = None, newline: str | None = None
    ) -> int:
        if path.name.startswith("nats-"):
            raise PermissionError("test evidence write refused")
        return original(path, data, encoding=encoding, errors=errors, newline=newline)

    monkeypatch.setattr(Path, "write_text", refused)
    begun = time.monotonic()
    fail("opening")
    assert time.monotonic() - begun < 0.1
    assert not hook_records._recently(URL)
    monkeypatch.setattr(hook_records, "_unanswered", set())
    fail("gate")
    lines = hold_lines()
    assert len(lines) == 1
    assert json.loads(lines[0][len(PREFIX) :])["previous"] == "unknown"
    assert hook_records._recently(URL)


@pytest.mark.feature("hooks-follow-the-records")
def test_a_failed_rewrite_does_not_name_an_expired_failure_as_recent(
    fail: Callable[[str], None], monkeypatch: pytest.MonkeyPatch, hold_lines: Callable[[], list[str]]
) -> None:
    real_time = time.time
    old = real_time() - 16
    monkeypatch.setattr(time, "time", lambda: old)
    monkeypatch.setattr(os, "getpid", lambda: 101)
    fail("opening")
    first = mark(f"{URL} gave one hook no answer")
    os.utime(first, (old, old))
    monkeypatch.setattr(time, "time", real_time)

    def refused(path: Path, data: str, encoding: str | None = None) -> int:
        raise PermissionError("test evidence rewrite refused")

    monkeypatch.setattr(Path, "write_text", refused)
    monkeypatch.setattr(hook_records, "_unanswered", set())
    monkeypatch.setattr(os, "getpid", lambda: 202)
    fail("gate")
    assert hold_lines() == []
    monkeypatch.setattr(hook_records, "_unanswered", set())
    monkeypatch.setattr(os, "getpid", lambda: 303)
    fail("gate")
    lines = hold_lines()
    assert len(lines) == 1
    facts = json.loads(lines[0][len(PREFIX) :])
    assert facts["previous"] == "unknown"
    assert facts["current"]["pid"] == 303
