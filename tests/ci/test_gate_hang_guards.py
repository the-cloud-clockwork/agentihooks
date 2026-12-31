"""The hang guards of the full gate hold the time its work takes while the CI machines are full."""

import re
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[2]
CUT_LEG_SECONDS = 1200 / 0.99
CUT_SCAN_SECONDS = 300


def job(workflow: str, name: str) -> dict[str, Any]:
    document: dict[str, Any] = yaml.safe_load((ROOT / ".github/workflows" / workflow).read_text())
    return document["jobs"][name]


def step(spec: dict[str, Any], name: str) -> dict[str, Any]:
    return next(entry for entry in spec["steps"] if entry.get("name") == name)


@pytest.mark.feature("gate-hang-guards-hold-full-machines")
def test_both_hang_guards_hold_the_work_full_machines_cut_with_room_to_spare() -> None:
    """Gate 53037655219 cut unit leg 2 at 1200 s with 99 percent of its tests done and the own rules scan at 300 s."""
    tests = step(job("test.yml", "unit"), "Run tests")
    scan = step(job("semgrep.yml", "scan"), "Scan own rules and new findings in parallel")
    assert tests["timeout-minutes"] * 60 == 1800 > 1.4 * CUT_LEG_SECONDS
    assert int(scan["env"]["WORKER_SECONDS"]) == 480 > 1.5 * CUT_SCAN_SECONDS


@pytest.mark.feature("gate-hang-guards-hold-full-machines")
@pytest.mark.parametrize("name", ["unit", "unit-rerun"])
def test_the_limits_around_the_tests_of_a_leg_end_after_them(name: str) -> None:
    spec = job("test.yml", name)
    tests = step(spec, "Run tests")
    capture = re.search(r"time\.monotonic\(\) \+ (\d+)\)", tests["run"])
    assert capture is not None
    assert int(capture[1]) == tests["timeout-minutes"] * 60 - 60
    assert spec["timeout-minutes"] == tests["timeout-minutes"] + 8


@pytest.mark.feature("gate-hang-guards-hold-full-machines")
def test_the_step_of_a_scan_ends_after_its_worker_and_the_kill_grace() -> None:
    scan = step(job("semgrep.yml", "scan"), "Scan own rules and new findings in parallel")
    worker = int(scan["env"]["WORKER_SECONDS"]) + int(scan["env"]["WORKER_GRACE"])
    assert worker < scan["timeout-minutes"] * 60
