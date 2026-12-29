import json
import shlex
import subprocess
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from scripts.gates import lift, log, modes
from scripts.gates.base import Who
from scripts.swarm import landing, trace_plan
from scripts.swarm.store import SwarmError
from scripts.swarm_ledger import ledger_workspace, storage

SLUG = "shell-edits"
TASK = "shell-edits-task"
AGENT = "engineer@123456-00001"


def git(root: Path, *words: str) -> str:
    return subprocess.run(["git", *words], cwd=root, check=True, capture_output=True, text=True).stdout.strip()


@dataclass
class Landing:
    root: Path
    folder: Path

    def plan(self, *areas: str) -> None:
        text = f"- repair the light | {', '.join(areas or ('light',))} | keep it lit\n"
        (self.folder / trace_plan.PLAN).write_text(text)
        pieces = trace_plan.parse(text, TASK)
        record = {
            "verdict": "pass",
            "plan_hash": trace_plan.plan_hash(pieces, trace_plan.intent({}, TASK)),
            "pieces": [{"areas": list(piece.areas), "kept": True} for piece in pieces],
            "reasons": [],
        }
        (self.folder / trace_plan.VERDICT).write_text(json.dumps(record))

    def shell_edit(self, name: str) -> None:
        subprocess.run(["bash", "-c", f"printf 'changed\\n' > {shlex.quote(name)}"], cwd=self.root, check=True)
        git(self.root, "add", "--", name)
        git(self.root, "commit", "-qm", "shell edit")

    def judge(self) -> None:
        landing.judge(self.root, SLUG)

    def rows(self) -> list[dict[str, Any]]:
        path = log.gate_log_path(SLUG)
        return [json.loads(row) for row in path.read_text().splitlines()] if path.exists() else []


@pytest.fixture
def work(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Landing:
    root = tmp_path / "repo"
    root.mkdir()
    git(root, "init", "-q", "-b", "work")
    git(root, "config", "user.name", "test")
    git(root, "config", "user.email", "test@example.invalid")
    for name in ("light/lamp.txt", "power/generator.txt"):
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("base\n")
    git(root, "add", ".")
    git(root, "commit", "-qm", "base")
    git(root, "update-ref", "refs/remotes/origin/dev", "HEAD")
    folder = ledger_workspace.folder(SLUG, TASK)
    folder.mkdir(parents=True)
    for key, value in {
        "AGENTIHOOKS_SWARM": SLUG,
        "AGENTIHOOKS_AGENT_NAME": AGENT,
        "AGENTIHOOKS_SWARM_TASK": TASK,
        "AGENTIHOOKS_GATE_QUIET": "off",
        "AGENTIHOOKS_GATE_ONE_PUSH": "off",
        "AGENTIHOOKS_GATE_BUILD": "enforce",
    }.items():
        monkeypatch.setenv(key, value)
    monkeypatch.delenv("AGENTIHOOKS_GATE_BUILD_LAND", raising=False)
    monkeypatch.setattr(modes, "swarm_gates", lambda *args: None)
    monkeypatch.setattr(lift, "_shared", lambda home: None)
    monkeypatch.setattr("scripts.gates.build_landing.connect", lambda: SimpleNamespace(redis=None))
    monkeypatch.setattr(storage, "read_ledger", lambda *args: {})
    monkeypatch.setattr(storage, "read_ids", lambda *args: ())
    monkeypatch.setattr(landing.blocker_window, "held_push", lambda *args: None)
    monkeypatch.setattr(landing, "_check_shell_guards", lambda payload: None)
    work = Landing(root, folder)
    work.plan()
    return work


@pytest.mark.feature("build-gate-shell-edits-at-landing")
def test_an_outside_shell_edit_is_named_and_observed_even_when_build_is_enforced(work: Landing) -> None:
    work.shell_edit("power/generator.txt")
    work.judge()
    rows = work.rows()
    assert len(rows) == 1
    assert (rows[0]["gate"], rows[0]["kind"]) == ("build-land", "observe")
    assert "power/generator.txt" in rows[0]["reason"]
    assert "outside your traced plan" in rows[0]["reason"]
    assert "light/lamp.txt" not in rows[0]["reason"]


@pytest.mark.feature("build-gate-shell-edits-at-landing")
@pytest.mark.parametrize(
    ("plan", "verdict", "why"),
    [
        (None, None, "no traced plan yet"),
        ("- repair the power | power | keep it running\n", None, "no verdict for its current text"),
        (None, {"verdict": "fail", "reasons": ["the piece is vague"]}, "failed its trace: the piece is vague"),
    ],
    ids=["no-plan", "untraced-plan", "failed-trace"],
)
def test_a_shell_edit_landed_before_a_passed_trace_is_observed(
    work: Landing, plan: str | None, verdict: dict[str, Any] | None, why: str
) -> None:
    if plan is not None:
        (work.folder / trace_plan.PLAN).write_text(plan)
    elif verdict is None:
        (work.folder / trace_plan.PLAN).unlink()
    if verdict is not None:
        path = work.folder / trace_plan.VERDICT
        path.write_text(json.dumps(json.loads(path.read_text()) | verdict))
    work.shell_edit("light/lamp.txt")
    work.judge()
    rows = work.rows()
    assert [(row["gate"], row["kind"]) for row in rows] == [("build-land", "observe")]
    assert why in rows[0]["reason"]


@pytest.mark.feature("build-gate-shell-edits-at-landing")
def test_a_named_shell_edit_passes_even_if_the_landing_gate_is_later_enforced(
    work: Landing, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_GATE_BUILD_LAND", "enforce")
    work.shell_edit("light/lamp.txt")
    work.judge()
    assert work.rows() == []


@pytest.mark.feature("build-gate-shell-edits-at-landing")
def test_enforcement_can_only_be_enabled_for_the_new_gate_explicitly(
    work: Landing, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_GATE_BUILD_LAND", "enforce")
    work.shell_edit("power/generator.txt")
    with pytest.raises(SwarmError, match="power/generator.txt"):
        work.judge()
    assert work.rows()[0]["kind"] == "deny"


@pytest.mark.feature("build-gate-shell-edits-at-landing")
def test_a_master_lift_allows_an_ordered_repair_and_keeps_its_observation(
    work: Landing, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_GATE_BUILD_LAND", "enforce")
    work.shell_edit("power/generator.txt")
    lift.lift_agent(Who(name=AGENT, swarm=SLUG, task=TASK), "build-land")
    work.judge()
    observed = [row for row in work.rows() if row["kind"] == "observe"]
    assert len(observed) == 1
    assert "lifted" in observed[0]["reason"]
    assert "power/generator.txt" in observed[0]["reason"]


@pytest.mark.feature("build-gate-shell-edits-at-landing")
def test_a_retraced_repair_and_repository_named_area_pass(work: Landing, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("AGENTIHOOKS_GATE_BUILD_LAND", "enforce")
    work.shell_edit("power/generator.txt")
    work.plan("repo:power")
    work.judge()
    assert work.rows() == []


@pytest.mark.feature("build-gate-shell-edits-at-landing")
def test_dev_content_is_not_attributed_to_the_shell_edit(work: Landing) -> None:
    work.shell_edit("power/generator.txt")
    git(work.root, "update-ref", "refs/remotes/origin/dev", "HEAD")
    work.shell_edit("light/lamp.txt")
    work.judge()
    assert work.rows() == []


@pytest.mark.feature("build-gate-shell-edits-at-landing")
def test_a_rename_out_of_an_unplanned_area_names_the_source(work: Landing) -> None:
    git(work.root, "mv", "power/generator.txt", "light/moved.txt")
    git(work.root, "commit", "-qm", "rename")
    work.judge()
    assert "power/generator.txt" in work.rows()[0]["reason"]


@pytest.mark.feature("build-gate-shell-edits-at-landing")
def test_a_deleted_unplanned_file_is_named(work: Landing) -> None:
    git(work.root, "rm", "power/generator.txt")
    git(work.root, "commit", "-qm", "delete")
    work.judge()
    assert "power/generator.txt" in work.rows()[0]["reason"]


@pytest.mark.feature("build-gate-shell-edits-at-landing")
def test_an_unreadable_dev_diff_is_visible_in_the_log(work: Landing) -> None:
    git(work.root, "update-ref", "-d", "refs/remotes/origin/dev")
    work.shell_edit("light/lamp.txt")
    work.judge()
    assert any("origin/dev" in row["reason"] for row in work.rows())
