"""The fresh session check that the record of what a session was told names the section and which text went out."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from hooks.context import doctrine_triggers, enforcement
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit

CHECK = "told-record-names-section"
HELD = "CI-MANIFESTO#2.1"
PLAIN = "shared/security"


@pytest.fixture
def loaded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    section = {"digest": "Fix in a worktree.", "triggers": [], "enforcements": [], "assets": {}}
    index = tmp_path / "home" / "doctrine" / "index.json"
    index.parent.mkdir(parents=True)
    index.write_text(json.dumps({"docs": [], "sidecar": {"sections": {HELD: section, PLAIN: section}}}))
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "home"))
    entries = [
        {"id": "digest", "type": "section", "section": HELD, "message": "Never live patch."},
        {"id": "plain", "type": "section", "section": PLAIN},
        {"id": "short", "type": "section", "section": "shared/gone", "message": "Keep secrets out."},
        {"id": "neither", "type": "section", "section": "shared/gone"},
        {"id": "message", "message": "no section"},
    ]
    monkeypatch.setattr(enforcement, "load_all_enforcements", lambda: entries)
    return entries


@pytest.mark.feature("told-record-names-section")
def test_the_check_passes_when_the_record_agrees_with_each_text_told(loaded: list[dict[str, Any]]) -> None:
    assert fresh_proof.CHECKS[CHECK]() is True


@pytest.mark.feature("told-record-names-section")
def test_the_check_fails_in_a_session_that_loads_no_section_enforcement(loaded: list[dict[str, Any]]) -> None:
    del loaded[:4]
    assert fresh_proof.CHECKS[CHECK]() is False


@pytest.mark.feature("told-record-names-section")
@pytest.mark.parametrize("field", ["section_digest", "section_short_text"])
def test_the_check_fails_once_the_record_names_one_text_for_every_section(
    loaded: list[dict[str, Any]], monkeypatch: pytest.MonkeyPatch, field: str
) -> None:
    told = doctrine_triggers.section_told
    monkeypatch.setattr(doctrine_triggers, "section_told", lambda entry: (field, told(entry)[1]))
    assert fresh_proof.CHECKS[CHECK]() is False
