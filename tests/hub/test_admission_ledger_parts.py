import json
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.hub import admission
from scripts.swarm_ledger import request_metrics, write_parts
from tests.hub.test_admission import SLUG, ask
from tests.hub.test_admission import rig as rig

MARKER = " ledger_write="


@pytest.mark.feature("ledger-write-parts")
def test_a_late_start_line_names_the_slow_answer_of_its_claim_write(
    rig: SimpleNamespace, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    now = [1_000]
    rig.admitter.clock = lambda: now[0]
    original = rig.ledger.update_task

    def seconds() -> float:
        return now[0] / 1000

    def slow(slug: str, *args: Any, **kwargs: Any) -> Any:
        write_parts.add({"retry": "revision_conflict", "pause_ms": 250})
        with monkeypatch.context() as timed:
            timed.setattr(request_metrics.time, "perf_counter", seconds)
            with request_metrics.command("POST", f"/api/v1/ledgers/{slug}/operations"):
                with request_metrics.waiting():
                    now[0] += 500
                with request_metrics.step("summary_read"):
                    now[0] += admission.ANSWER_MS
        return original(slug, *args, **kwargs)

    monkeypatch.setattr(rig.ledger, "update_task", slow)

    assert rig.admitter.admit(SLUG, ask()) is not None

    [line] = [row for row in capsys.readouterr().err.splitlines() if row.startswith("hub: events admission")]
    assert f" ledger={admission.ANSWER_MS + 500} " in line
    parts, _ = json.JSONDecoder().raw_decode(line.split(MARKER, 1)[1])
    assert parts == [
        {"retry": "revision_conflict", "pause_ms": 250},
        {
            "request": "POST operations",
            "outcome": "ok",
            "wall_ms": admission.ANSWER_MS + 500,
            "waited_ms": 500,
            "worked_ms": admission.ANSWER_MS,
            "lock_ms": 500,
            "database_ms": 0,
            "steps": {"summary_read": admission.ANSWER_MS},
        },
    ]


@pytest.mark.feature("ledger-write-parts")
def test_a_start_whose_write_left_no_part_keeps_its_line_as_it_was(
    rig: SimpleNamespace, capsys: pytest.CaptureFixture[str]
) -> None:
    assert rig.admitter.admit(SLUG, ask()) is not None
    assert MARKER not in capsys.readouterr().out
