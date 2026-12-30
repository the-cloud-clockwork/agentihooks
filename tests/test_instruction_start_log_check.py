import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest

from hooks import hook_manager
from hooks.context import instructions_loaded
from scripts.profiles import loaded
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit
NAME = "instruction-start-log"


@pytest.mark.feature("instruction-load-logger")
def test_instruction_start_log_check_is_registered_and_passes() -> None:
    from scripts.feature_checks import instruction_start_log

    assert fresh_proof.CHECKS[NAME] is instruction_start_log.startup
    assert fresh_proof.CHECKS[NAME]() is True


@pytest.mark.feature("instruction-load-logger")
def test_instruction_start_log_check_rejects_missing_start_rows(monkeypatch: pytest.MonkeyPatch) -> None:
    def ignored(payload: dict[str, Any]) -> None:
        return None

    monkeypatch.setitem(hook_manager.EVENT_HANDLERS, "InstructionsLoaded", ignored)
    assert fresh_proof.CHECKS[NAME]() is False


@pytest.mark.feature("instruction-load-logger")
def test_instruction_start_log_check_rejects_wrong_recorded_characters(monkeypatch: pytest.MonkeyPatch) -> None:
    record = instructions_loaded.record

    def wrong(payload: Mapping[str, Any]) -> None:
        record(payload)
        path = instructions_loaded.log_path()
        rows = [json.loads(line) for line in path.read_text().splitlines()]
        for row in rows:
            row["chars"] = 0
        path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")

    monkeypatch.setattr(instructions_loaded, "record", wrong)
    assert fresh_proof.CHECKS[NAME]() is False


@pytest.mark.feature("instruction-load-logger")
def test_instruction_start_log_check_rejects_wrong_command_sum(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(loaded, "totals", lambda session: {"session_start": (2, 99)})
    assert fresh_proof.CHECKS[NAME]() is False


@pytest.mark.feature("instruction-load-logger")
def test_instruction_start_log_check_rejects_a_missing_startup_matcher(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from scripts.feature_checks import instruction_start_log

    settings = tmp_path / "settings.json"
    settings.write_text(json.dumps({"hooks": {"InstructionsLoaded": [{"matcher": "include"}]}}))
    monkeypatch.setattr(instruction_start_log, "SETTINGS", settings)
    assert fresh_proof.CHECKS[NAME]() is False
