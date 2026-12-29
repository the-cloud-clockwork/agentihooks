from __future__ import annotations

import json
from pathlib import Path
from shutil import copyfile

import pytest

from hooks.context import quota_usage
from scripts.profiles import render

pytestmark = pytest.mark.unit
FIXTURES = Path(__file__).parent / "fixtures" / "injections"
GROUPS = {
    "banner": "=== CONTEXT INJECTION ===\nagentihooks active\n",
    "enforcement": "=== ENFORCEMENTS [IMPORTANT] ===\nkeep branches safe\n",
    "quota": "ATTENTION TO QOUTA USAGE\n7D REMAINING: 51% | resets Sun 11:00 UTC\n",
    "tool memory": "=== TOOL MEMORY ===\nread once\n",
    "inbox": "=== INBOX: message one from peer ===\nhello\n",
    "doctrine": "=== DOCTRINE ===\nread the rule\n",
    "connector": "=== CONNECTOR ===\nconnected\n",
}


@pytest.mark.parametrize("harness,calls", [("claude", 2), ("codex", 3)])
@pytest.mark.feature("session-injection-measure")
def test_fixture_reports_every_group_and_tool_calls(
    harness: str, calls: int, capsys: pytest.CaptureFixture[str]
) -> None:
    assert render.main(["injections", str(FIXTURES / f"{harness}.jsonl"), "--json"]) == 0
    session = json.loads(capsys.readouterr().out)["sessions"][0]
    assert session["groups"] == {name: len(text) for name, text in GROUPS.items()}
    assert session["tool_calls"] == calls
    assert session["total"]["characters"] == sum(map(len, GROUPS.values()))
    assert session["session_id"] == f"{harness}-fixture"


@pytest.mark.parametrize(
    "told",
    [
        quota_usage.quota_banner("s", limits={"seven_day": {"used_percentage": 49}}),
        "QUOTA WARNING — Codex account one\nweek changed",
    ],
)
@pytest.mark.feature("session-injection-measure")
def test_quota_texts_without_a_title_line_count_as_quota(
    told: str, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    before = GROUPS["enforcement"]
    row = {"type": "attachment", "attachment": {"type": "hook_additional_context", "content": before + told}}
    path = tmp_path / "quota.jsonl"
    path.write_text(json.dumps(row))
    assert render.main(["injections", str(path), "--json"]) == 0
    groups = json.loads(capsys.readouterr().out)["sessions"][0]["groups"]
    assert groups == {**dict.fromkeys(GROUPS, 0), "enforcement": len(before), "quota": len(told)}


@pytest.mark.parametrize("harness", ["claude", "codex"])
@pytest.mark.feature("session-injection-measure")
def test_session_id_resolves_configured_transcripts(
    harness: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    session_id = f"{harness}-fixture"
    home = tmp_path / harness
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "claude"))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))
    monkeypatch.setenv("AGENTIHOOKS_HOME", str(tmp_path / "agentihooks"))
    path = (
        home / "projects" / "project" / f"{session_id}.jsonl"
        if harness == "claude"
        else home / "sessions" / "2026" / "12" / "28" / f"rollout-2026-12-28-{session_id}.jsonl"
    )
    path.parent.mkdir(parents=True)
    copyfile(FIXTURES / f"{harness}.jsonl", path)
    assert render.main(["injections", session_id, "--json"]) == 0
    session = json.loads(capsys.readouterr().out)["sessions"][0]
    assert session["transcript"] == str(path)
    assert session["groups"]["doctrine"] == len(GROUPS["doctrine"])


@pytest.mark.feature("session-injection-measure")
def test_text_report_includes_groups_and_calls(capsys: pytest.CaptureFixture[str]) -> None:
    assert render.main(["injections", str(FIXTURES / "claude.jsonl")]) == 0
    text = capsys.readouterr().out
    assert "tool calls: 2" in text
    for group, content in GROUPS.items():
        assert f"{group}: {len(content)} characters" in text


@pytest.mark.feature("session-injection-measure")
def test_json_repeat_failure_stays_json(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    row = {"type": "attachment", "attachment": {"type": "hook_success", "content": "same"}}
    path = tmp_path / "repeat.jsonl"
    path.write_text("\n".join([json.dumps(row)] * 2))
    assert render.main(["injections", str(path), "--json", "--max-repeated", "0"]) == 1
    session = json.loads(capsys.readouterr().out)["sessions"][0]
    assert session["total"]["repeats"] == 1
