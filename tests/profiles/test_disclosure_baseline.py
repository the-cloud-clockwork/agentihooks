from __future__ import annotations

import json
import runpy
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

from scripts.profiles import injections

ROOT = Path(__file__).resolve().parents[2]
TOOLS = ROOT / "evidence" / "disclosure" / "tools"


@pytest.mark.feature("disclosure-baseline-evidence")
def test_committed_transcript_tool_preserves_grouping_and_missing_file_error(tmp_path: Path) -> None:
    transcript = tmp_path / "session.jsonl"
    row = {"type": "attachment", "attachment": {"type": "hook_success", "hookEvent": "SessionStart", "content": "é"}}
    transcript.write_text("\n".join(json.dumps(item) for item in [row, row]), encoding="utf-8")
    command = [sys.executable, str(TOOLS / "measure_injection.py")]
    result = subprocess.run([*command, str(transcript)], capture_output=True, text=True, timeout=30)
    expected, _ = injections.report(transcript)
    assert result.returncode == 0, result.stderr
    assert result.stdout == "\n".join(expected) + "\n"
    missing = subprocess.run([*command, str(tmp_path / "absent.jsonl")], capture_output=True, text=True, timeout=30)
    assert missing.returncode == 1
    assert "ERROR:" in missing.stderr


@pytest.mark.feature("disclosure-baseline-evidence")
def test_snapshot_distinguishes_characters_bytes_and_missing_files(tmp_path: Path) -> None:
    tool = runpy.run_path(str(TOOLS / "measure_snapshot.py"))
    path = tmp_path / "CLAUDE.md"
    path.write_text("é\n", encoding="utf-8")
    assert tool["file_size"](path) == {"status": "measured", "characters": 2, "bytes": 3, "lines": 1}
    assert tool["file_size"](tmp_path / "absent") == {"status": "missing"}


@pytest.mark.feature("disclosure-baseline-evidence")
def test_snapshot_renders_eight_isolated_homes_with_source_provenance(tmp_path: Path) -> None:
    tool = runpy.run_path(str(TOOLS / "measure_snapshot.py"))
    commands: list[list[str]] = []

    def render(argv: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        commands.append(argv)
        assert argv[1:4] == ["-m", "scripts.profiles.render", "render"]
        env = kwargs["env"]
        assert env["AGENTIHOOKS_BUNDLE_PATH"] == str(tmp_path / "bundle")
        assert Path(env["HOME"]).is_relative_to(Path(argv[-1]))
        assert "ANTHROPIC_API_KEY" not in env and "OPENAI_API_KEY" not in env
        profile, agent = argv[4], argv[6]
        home = Path(argv[-1]) / "profiles" / profile / agent
        home.mkdir(parents=True)
        (home / ("CLAUDE.md" if agent == "claude" else "AGENTS.md")).write_text("hello\n", encoding="utf-8")
        return subprocess.CompletedProcess(argv, 0, "", "")

    result = tool["snapshot"](
        tmp_path / "source",
        tmp_path / "bundle",
        "historical",
        "code-pin",
        "bundle-pin",
        render,
        profiles=("anton", "engineer", "master", "cicd"),
    )
    assert result["code_ref"] == "code-pin" and result["bundle_ref"] == "bundle-pin"
    assert {(row["profile"], row["agent"]) for row in result["profiles"]} == {
        (profile, agent) for profile in ("anton", "engineer", "master", "cicd") for agent in ("claude", "codex")
    }
    assert len(commands) == 8
    assert all(row["persona"]["characters"] == 6 and row["status"] == "measured" for row in result["profiles"])


@pytest.mark.feature("disclosure-baseline-evidence")
def test_baseline_proof_checks_out_only_pinned_source_repositories() -> None:
    workflow = yaml.safe_load((ROOT / ".github" / "workflows" / "proofs.yml").read_text())
    job = workflow["jobs"]["disclosure-baseline"]
    assert "github.actor" in job["if"] and "github.triggering_actor" in job["if"]
    assert job["if"].count("contains(fromJSON(") == 2
    checkouts = [step["with"] for step in job["steps"] if step.get("uses") == "actions/checkout@v4"]
    assert len(checkouts) == 2
    assert all(
        (len(checkout["ref"]) == 40 or checkout["ref"] == "${{ github.sha }}")
        and checkout["persist-credentials"] is False
        and checkout["repository"] == "the-cloud-clockwork/agentihooks"
        and "token" not in checkout
        for checkout in checkouts
    )
    archives = next(
        step for step in job["steps"] if step.get("name") == "Read pinned private source archives through the API"
    )
    downloads = [line.split()[2] for line in archives["run"].splitlines() if line.startswith("gh api ")]
    assert len(downloads) == 2
    assert all(
        path.startswith("repos/the-cloud-clockwork/agentihooks-bundle/tarball/") and len(path.rsplit("/", 1)[1]) == 40
        for path in downloads
    )
    assert archives["env"]["GH_TOKEN"] == "${{ steps.source-token.outputs.token }}"
