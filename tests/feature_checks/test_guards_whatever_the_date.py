"""The fresh session check of the guards fails once a date ends one, a guard lets its call through or one is gone."""

import json
import time
from pathlib import Path
from typing import Any

import pytest

from hooks.context import conditions
from scripts.feature_checks import guards_whatever_the_date as check
from scripts.swarm import fresh_proof

NINTH_OF_JANUARY_S = 1_799_452_800.0
REFUSES = "import sys\nsys.exit(2)\n"
PASSES = "import sys\nsys.exit(0)\n"


def _bundle(monkeypatch: pytest.MonkeyPatch, folder: Path, script: str) -> None:
    folder.mkdir(parents=True)
    (folder / f"pre-bash-{check.BUNDLE_GUARD}").write_text(script)
    monkeypatch.setattr(conditions, "layer_dirs", lambda state, cwd=None: ([("bundle", folder)], []))


@pytest.mark.feature("conditions-never-end")
def test_the_check_is_registered_and_passes_with_the_clock_years_ahead() -> None:
    assert fresh_proof.CHECKS["guards-fire-whatever-the-date"] is check.fires
    assert check.AHEAD_S > NINTH_OF_JANUARY_S + 4 * 365 * 86_400
    assert check.fires()
    assert check.package_guard() == {"refused": [2], "passed": [0]}


@pytest.mark.feature("conditions-never-end")
def test_the_check_fails_once_a_date_takes_a_condition_out_of_the_scan(monkeypatch: pytest.MonkeyPatch) -> None:
    runtime = conditions.runtime_dir()
    runtime.mkdir(parents=True, exist_ok=True)
    (runtime / "pre-Bash-guard.sh").write_text("exit 0\n")
    scan = conditions.scan_layers

    def ends_on_the_ninth(layers: list[tuple[str, Path]]) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        return ([], []) if time.time() > NINTH_OF_JANUARY_S else scan(layers)

    assert check.unscanned() == []
    monkeypatch.setattr(conditions, "scan_layers", ends_on_the_ninth)
    assert str(runtime / "pre-Bash-guard.sh") in check.unscanned()
    assert not check.fires()


@pytest.mark.feature("conditions-never-end")
def test_the_check_fails_once_the_package_guard_lets_the_edit_through(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(conditions, "execute", lambda entry, step, payload, timeout: {"returncode": 0})
    assert check.package_guard() == {"refused": [0], "passed": [0]}
    assert not check.fires()


@pytest.mark.feature("conditions-never-end")
def test_the_check_fails_once_the_package_guard_is_gone(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(check, "PACKAGE_GUARD", "gone.py")
    assert check.package_guard() == {"refused": [], "passed": []}
    assert not check.fires()


@pytest.mark.feature("conditions-never-end")
def test_a_loaded_bundle_guard_must_refuse_and_no_loaded_bundle_asks_nothing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(conditions, "layer_dirs", lambda state, cwd=None: ([], []))
    assert check.bundle_guard() == []
    assert check.fires()
    _bundle(monkeypatch, tmp_path / "refuses" / ".claude" / "conditions", REFUSES)
    assert check.bundle_guard() == [2]
    assert check.fires()
    _bundle(monkeypatch, tmp_path / "passes" / ".claude" / "conditions", PASSES)
    assert check.bundle_guard() == [0]
    assert not check.fires()


@pytest.mark.feature("conditions-never-end")
def test_the_report_names_the_machine_the_minute_and_the_clock_of_the_check(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert check.main() == 0
    said = json.loads(capsys.readouterr().out)
    assert said["fires"] is True
    assert said["clock_of_the_check"] == "2032-01-01T00:00:00+00:00"
    assert said["machine"] and said["read_at"]
    assert said["unscanned"] == []
    assert said["package_guard"] == {"refused": [2], "passed": [0]}
