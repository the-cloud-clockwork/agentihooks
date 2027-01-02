"""The agentihooks doctrine command: what check refuses, its options, and how deep read goes."""

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from hooks import config
from scripts import cli_delegates
from scripts.doctrine import cli
from tests.profiles.doctrine_world import disclose
from tests.profiles.doctrine_world import doctrine_world as doctrine_world
from tests.profiles.test_disclosure import TWO_ONE
from tests.profiles.test_disclosure import disclosed as disclosed
from tests.profiles.test_doctrine_sidecar import SIDECAR, _render
from tests.test_profile_render import _commit, _write
from tests.test_profile_render import world as world

REPO = Path(__file__).resolve().parents[1]
BARE = "the profile engineer cites §4.4, which the Development Manifesto does not hold"
DEVELOPMENT = "# Development Manifesto\n\n## 4. The Cycle\n\nFOUR MARKER\n\n### 4.4 Review\n\nFOUR FOUR MARKER\n"


def _plant(world: dict[str, Path]) -> None:
    _write(world["profiles"] / "engineer" / "CLAUDE.md", "BUNDLE ENGINEER MARKER\n\nReview follows §4.4.\n")
    _commit(world["bundle"], "a bare citation")


@pytest.mark.feature("doctrine-command")
def test_the_delegate_names_the_command_module() -> None:
    assert cli_delegates.DELEGATED_CLIS["doctrine"] == "scripts.doctrine.cli"
    assert cli_delegates.delegated_cli(["doctrine", "check"]) is cli.main


@pytest.mark.feature("doctrine-canary")
def test_canary_forwards_its_options_and_exit_code(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    seen: list[argparse.Namespace] = []

    def run(args: argparse.Namespace) -> int:
        seen.append(args)
        return 7

    monkeypatch.setattr(cli.canary, "main", run)
    report = tmp_path / "report.json"
    assert (
        cli.main(
            [
                "canary",
                "--profile",
                "engineer",
                "--profile",
                "master",
                "--agent",
                "claude",
                "--agent",
                "codex",
                "--disclosure",
                "off",
                "--disclosure",
                "on",
                "--case",
                "release-dance",
                "--case",
                "question-from-the-doctrine",
                "--tries",
                "3",
                "--bundle",
                str(tmp_path / "bundle"),
                "--out",
                str(tmp_path),
                "--report",
                str(report),
            ]
        )
        == 7
    )
    assert len(seen) == 1
    assert vars(seen[0]) == {
        "command": "canary",
        "profile": ["engineer", "master"],
        "agent": ["claude", "codex"],
        "disclosure": ["off", "on"],
        "case": ["release-dance", "question-from-the-doctrine"],
        "tries": 3,
        "bundle": tmp_path / "bundle",
        "out": tmp_path,
        "report": report,
    }


@pytest.mark.feature("doctrine-command")
def test_check_exits_1_on_a_planted_violation(
    doctrine_world: dict[str, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    home = _render(doctrine_world, SIDECAR)
    assert cli.main(["check", "--home", str(home)]) == 0
    assert capsys.readouterr().out.splitlines()[-1] == "0 faults"
    _plant(doctrine_world)

    assert cli.main(["check", "--home", str(home)]) == 1

    out = capsys.readouterr().out.splitlines()
    assert [line for line in out if line.startswith("FAULT")] == [f"FAULT: {BARE}"]
    assert out[-1] == "1 faults"


@pytest.mark.feature("doctrine-command")
def test_check_reads_a_bare_paragraph_as_the_development_manifesto(
    doctrine_world: dict[str, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    home = _render(doctrine_world, SIDECAR)
    _write(doctrine_world["bundle"] / "manifestos" / "DEVELOPMENT-MANIFESTO.md", DEVELOPMENT)
    _plant(doctrine_world)

    assert cli.main(["check", "--home", str(home)]) == 0

    assert capsys.readouterr().out.splitlines()[-1] == "0 faults"


@pytest.mark.feature("doctrine-command")
def test_check_exits_1_on_a_size_over_budget(
    doctrine_world: dict[str, Path], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.profiles import measure, render

    monkeypatch.setattr(config, "AGENTIHOOKS_DISCLOSURE", True)
    monkeypatch.setattr(measure, "render_scratch", lambda name, agent, scratch: render.render_claude(name))
    bundle = doctrine_world["bundle"]
    _write(bundle / "doctrine.yaml", SIDECAR)
    _write(bundle / "templates" / "change.md", "CHANGE TEMPLATE\n")
    _write(bundle / "enforcements.json", json.dumps({"enforcements": [{"id": "no-live-patches"}]}))
    disclose(doctrine_world["profiles"])
    _write(doctrine_world["profiles"] / "engineer" / "CLAUDE.md", "r" * 4001)
    _commit(bundle, "a role over its budget")

    assert cli.main(["check", "--profile", "engineer"]) == 1

    assert "role budget exceeded" in capsys.readouterr().err


@pytest.mark.feature("doctrine-command")
def test_check_prints_json(doctrine_world: dict[str, Path], capsys: pytest.CaptureFixture[str]) -> None:
    home = _render(doctrine_world, SIDECAR)
    _plant(doctrine_world)

    assert cli.main(["check", "--json", "--home", str(home)]) == 1

    report = json.loads(capsys.readouterr().out)
    assert report["ok"] is False
    assert report["sizes"]["kernel"]["budget"] == 12_000
    assert report["findings"] == [{"kind": "citation", "where": "engineer/CLAUDE.md", "message": BARE, "soft": False}]


@pytest.mark.feature("doctrine-command")
def test_check_of_the_linked_bundle_needs_no_home(
    doctrine_world: dict[str, Path], capsys: pytest.CaptureFixture[str]
) -> None:
    _write(doctrine_world["bundle"] / "doctrine.yaml", "version: 1\nsections:\n  shared/security: {digest: Floor.}\n")
    assert cli.main(["check", "--bundle"]) == 0
    _write(doctrine_world["bundle"] / "doctrine.yaml", "version: 1\nsections:\n  shared/gone: {digest: Gone.}\n")
    capsys.readouterr()

    assert cli.main(["check", "--bundle"]) == 1

    assert "FAULT: shared/gone names no heading" in capsys.readouterr().out


@pytest.mark.feature("doctrine-command")
def test_check_of_a_named_bundle_folder_reads_that_folder(tmp_path: Path) -> None:
    bundle = tmp_path / "other"
    _write(bundle / ".claude" / "CLAUDE.md", "## Security\n\nFLOOR\n")
    _write(bundle / "doctrine.yaml", "version: 1\nsections:\n  shared/gone: {digest: Gone.}\n")
    command = [sys.executable, "-m", "scripts.doctrine.cli", "check", "--bundle", str(bundle), "--json"]

    done = subprocess.run(command, cwd=REPO, env=dict(os.environ), capture_output=True, text=True)

    assert done.returncode == 1, done.stderr
    findings = json.loads(done.stdout)["findings"]
    assert [row["where"] for row in findings if row["kind"] != "coverage"] == ["shared/gone"]
    assert [row["soft"] for row in findings if row["where"] == "ci.2"] == [True]


@pytest.mark.feature("doctrine-command")
def test_check_of_a_profile_renders_it_apart(
    doctrine_world: dict[str, Path], monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from scripts.profiles import measure, render

    disclose(doctrine_world["profiles"])
    _plant(doctrine_world)
    asked: list[str] = []

    def rendered(name: str, agent: str, scratch: Path) -> Path:
        asked.append(name)
        home = render.render_claude(name)
        assert home is not None
        return home

    monkeypatch.setattr(measure, "render_scratch", rendered)

    assert cli.main(["check", "--profile", "engineer"]) == 1

    assert asked == ["engineer"]
    assert f"FAULT: {BARE}" in capsys.readouterr().out


@pytest.mark.feature("doctrine-command")
def test_read_goes_as_deep_as_asked(disclosed: Path, capsys: pytest.CaptureFixture[str]) -> None:
    two = "## 2. Code Only\n\nTWO MARKER\n\n"

    def read(*options: str) -> str:
        assert cli.main(["read", "CI Manifesto §2", *options, "--home", str(disclosed)]) == 0
        return capsys.readouterr().out

    assert read() == read("--depth", "0") == two
    assert read("--depth", "1") == two + TWO_ONE


@pytest.mark.feature("doctrine-command")
@pytest.mark.parametrize(
    ("arguments", "reason"),
    [(["shared/security", "--depth", "1"], "no numbered section"), (["ci#2", "--depth", "-1"], "nonnegative")],
)
def test_read_refuses_a_depth_it_cannot_follow(
    disclosed: Path, capsys: pytest.CaptureFixture[str], arguments: list[str], reason: str
) -> None:
    assert cli.main(["read", *arguments, "--home", str(disclosed)]) == 1
    assert reason in capsys.readouterr().err
