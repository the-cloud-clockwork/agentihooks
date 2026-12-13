"""The live check of the master warrant gate over the shipped build and over a part that no longer holds."""

import runpy
import sys

import pytest

from scripts.feature_checks import master_warrant as check

pytestmark = pytest.mark.unit

HELD = [
    "the master warrant gate holds: one incident refused",
    "the master warrant gate holds: two incidents pass",
    "the master warrant gate holds: unwarranted comment refused",
    "the master warrant gate holds: proven cause passes",
    "the master warrant gate holds: enforce by default",
    "the master warrant gate holds: ledger write chain",
]


@pytest.mark.feature("master-warrant")
def test_the_shipped_build_holds_every_part(capsys: pytest.CaptureFixture[str]) -> None:
    assert check.main() == 0
    assert capsys.readouterr().out.splitlines() == HELD


@pytest.mark.feature("master-warrant")
def test_a_part_that_no_longer_holds_fails_by_name(capsys: pytest.CaptureFixture[str]) -> None:
    parts = ((check.PARTS[0][0], lambda: False), *check.PARTS[1:])
    assert check.main(parts) == 1
    assert capsys.readouterr().out.splitlines() == [
        "FAIL: the master warrant gate lacks: one incident refused",
        *HELD[1:],
    ]


@pytest.mark.feature("master-warrant")
def test_run_as_a_program_the_check_exits_with_its_status(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "argv", ["master_warrant"])
    with pytest.raises(SystemExit) as exited:
        runpy.run_module("scripts.feature_checks.master_warrant", run_name="__main__")
    assert exited.value.code == 0
