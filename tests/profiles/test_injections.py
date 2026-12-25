"""The injection measure counts what hooks added to a session and never a banner somebody quoted."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from hooks.context import instructions_loaded
from scripts.profiles import injections, render

pytestmark = pytest.mark.unit

BANNER = "=== ENFORCEMENT [IMPORTANT] ===\nno patches"


def _hook(text: str | list[str], event: str = "PreToolUse", kind: str = "hook_additional_context") -> dict[str, Any]:
    return {"type": "attachment", "attachment": {"type": kind, "hookEvent": event, "content": text}}


def _user(content: Any) -> dict[str, Any]:
    return {"type": "user", "message": {"content": content}}


QUOTED = [
    _user(f"why do I see this?\n{BANNER}"),
    _user([{"type": "tool_result", "tool_use_id": "t", "content": json.dumps(_hook(BANNER))}]),
    {"type": "assistant", "message": {"content": [{"type": "text", "text": BANNER}]}},
    {"type": "attachment", "attachment": {"type": "queued_command", "prompt": BANNER, "content": BANNER}},
    _hook("", kind="hook_success"),
]


def _lines(*rows: dict[str, Any]) -> list[str]:
    return [json.dumps(row) for row in rows]


def _file(folder: Path, *rows: dict[str, Any]) -> Path:
    path = folder / "s1.jsonl"
    path.write_text("\n".join(_lines(*rows)))
    return path


@pytest.mark.feature("session-injection-measure")
def test_quoted_banners_are_not_counted() -> None:
    assert injections.measure(_lines(*QUOTED)) == {}


@pytest.mark.feature("session-injection-measure")
def test_deliveries_and_exact_repeats_are_counted_by_event() -> None:
    size = len(BANNER)
    tallies = injections.measure(
        [
            *_lines(_hook([BANNER]), *QUOTED, _hook([BANNER]), _hook("started", "SessionStart", "hook_success")),
            "{broken",
        ]
    )
    assert tallies == {"PreToolUse": (2, 2 * size, 1, size), "SessionStart": (1, 7, 0, 0)}


@pytest.mark.feature("session-injection-measure")
def test_a_text_told_again_after_a_compaction_is_no_repeat() -> None:
    boundary = {"type": "system", "subtype": "compact_boundary"}
    assert injections.measure(_lines(_hook(BANNER), boundary, _hook(BANNER)))["PreToolUse"].repeats == 0


@pytest.mark.feature("session-injection-measure")
def test_the_command_fails_only_over_the_allowed_repeats(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = _file(tmp_path, *[_hook(BANNER)] * 3)
    assert render.main(["injections", str(path), "--max-repeated", "2"]) == 0
    assert "FAULT" not in capsys.readouterr().out
    assert render.main(["injections", str(path), "--max-repeated", "1"]) == 1
    assert f"FAULT: {path} repeats 2 deliveries, over 1" in capsys.readouterr().out
    assert render.main(["injections", str(path)]) == 0


@pytest.mark.feature("session-injection-measure")
def test_the_command_adds_the_instruction_files_of_the_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("hooks.config.AGENTIHOOKS_HOME", tmp_path / "state")
    rule = tmp_path / "rule.md"
    rule.write_text("rule")
    instructions_loaded.record({"session_id": "s1", "file_path": str(rule), "load_reason": "include"})
    assert render.main(["injections", str(_file(tmp_path, _hook(BANNER)))]) == 0
    assert "instructions by include: 1 files 4 characters" in capsys.readouterr().out


@pytest.mark.feature("session-injection-measure")
def test_a_missing_transcript_is_an_error(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert render.main(["injections", str(tmp_path / "gone.jsonl")]) == 1
    assert "ERROR" in capsys.readouterr().err
