import json
import sys

import pytest

from scripts.hive import reports
from scripts.swarm import master_critical, master_fallback
from tests.swarm.test_master_critical import CRITICAL_AT, ENV, Watched, front_door, watched  # noqa: F401
from tests.swarm.test_master_fallback_hive import HIVE, hive_master  # noqa: F401
from tests.swarm.test_tick import store  # noqa: F401

pytestmark = pytest.mark.unit


def watch_errors(held: Watched) -> list[str]:
    return [
        finding.summary
        for finding in master_critical.findings(held.store, "sw", held.at)
        if finding.kind == "master watch"
    ]


@pytest.mark.feature("master-fallback-malformed-hive-report")
@pytest.mark.parametrize(
    ("raw", "error"),
    [
        ("{not json", "JSONDecodeError"),
        (json.dumps({"names": "master@a1b2c3-0009"}), f"hive {HIVE}"),
        ("[]", f"hive {HIVE}"),
        ("0", f"hive {HIVE}"),
        ("null", f"hive {HIVE}"),
        ("[1]", f"hive {HIVE}"),
        ("{}", f"hive {HIVE}"),
        (json.dumps({"names": None}), f"hive {HIVE}"),
        (json.dumps({"names": [1]}), f"hive {HIVE}"),
    ],
)
def test_a_malformed_hive_report_records_a_watch_error_and_forces_no_start(
    hive_master: Watched,  # noqa: F811
    raw: str,
    error: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    held = hive_master
    front_door(held.store)
    held.store.redis.set(reports.key(HIVE), raw)
    held.at = CRITICAL_AT
    held.state.write_text('{"sw": 0}')

    master_fallback.pass_once(ENV, held.state)

    [summary] = watch_errors(held)
    assert summary.startswith("The master fallback watch of this swarm failed: ")
    assert error in summary
    [line] = capsys.readouterr().out.splitlines()
    printed = json.loads(line)
    assert printed["swarm"] == "sw"
    assert error in printed["error"]
    assert held.forced == []
    assert held.started == []
    assert master_critical.read(held.store, "sw") == {}
    assert master_fallback.load(held.state) == {"sw": 0}


class Flushes:
    def __init__(self) -> None:
        self.text = ""
        self.flushed = 0

    def write(self, text: str) -> int:
        self.text += text
        return len(text)

    def flush(self) -> None:
        self.flushed += 1


@pytest.mark.feature("master-fallback-malformed-hive-report")
def test_a_malformed_hive_report_flushes_each_watch_error_line(
    hive_master: Watched,  # noqa: F811
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    held = hive_master
    front_door(held.store)
    held.store.redis.set(reports.key(HIVE), "{not json")
    held.at = CRITICAL_AT
    out = Flushes()
    monkeypatch.setattr(sys, "stdout", out)

    master_fallback.pass_once(ENV, held.state)

    assert out.text.endswith("\n")
    assert out.flushed == len(out.text.splitlines())


@pytest.mark.feature("master-fallback-malformed-hive-report")
def test_a_well_formed_hive_report_keeps_the_bound_master_with_a_clean_watch(
    hive_master: Watched,  # noqa: F811
) -> None:
    held = hive_master
    name = front_door(held.store)
    held.store.redis.set(reports.key(HIVE), json.dumps({"names": [name]}))
    held.at = CRITICAL_AT
    held.state.write_text('{"sw": 0}')

    master_fallback.pass_once(ENV, held.state)

    assert watch_errors(held) == []
    assert held.forced == []
    assert held.started == []
    assert master_critical.read(held.store, "sw") == {}
    assert master_fallback.load(held.state) == {}
