import json
import os
import shlex
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from hooks.context import prepush_guard
from scripts import ci_prepush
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

    def plan(self, *areas: str, verdict: str = "pass") -> None:
        text = f"- repair the light | {', '.join(areas or ('light',))} | keep it lit\n"
        (self.folder / trace_plan.PLAN).write_text(text)
        pieces = trace_plan.parse(text, TASK)
        record = {
            "verdict": verdict,
            "plan_hash": trace_plan.plan_hash(pieces, trace_plan.intent({}, TASK)),
            "pieces": [{"areas": list(piece.areas), "kept": True} for piece in pieces],
            "reasons": ["as judged"],
        }
        (self.folder / trace_plan.VERDICT).write_text(json.dumps(record))

    def shell_edit(self, name: str) -> None:
        subprocess.run(["bash", "-c", f"printf 'changed\\n' > {shlex.quote(name)}"], cwd=self.root, check=True)
        git(self.root, "add", "--", name)
        git(self.root, "commit", "-qm", "shell edit")

    def judge(self) -> None:
        ci_prepush.stamp_path(self.root).write_text(git(self.root, "rev-parse", "HEAD") + "\n")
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
    ("before", "why"),
    [
        (lambda work: (work.folder / trace_plan.PLAN).unlink(), "no traced plan yet"),
        (
            lambda work: (work.folder / trace_plan.PLAN).write_text("- repair the power | power | keep it running\n"),
            "no verdict for its current text",
        ),
        (lambda work: work.plan(verdict="fail"), "the plan failed its trace: as judged"),
    ],
    ids=["no-plan", "untraced-plan", "failed-trace"],
)
def test_a_shell_edit_landed_before_a_passed_trace_is_observed(
    work: Landing, before: Callable[[Landing], object], why: str
) -> None:
    before(work)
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


def typed_push(work: Landing, command: str, *, key: str = "command", cwd: Path | None = None) -> None:
    ci_prepush.stamp_path(work.root).write_text(git(work.root, "rev-parse", "HEAD") + "\n")
    prepush_guard.check_prepush(
        {
            "tool_name": "Bash",
            "tool_input": {key: command},
            "cwd": str(cwd or work.root),
            "session_id": "typed-push-session",
        }
    )


@pytest.mark.feature("typed-push-landing-scope")
@pytest.mark.parametrize(
    "command",
    [
        "git push origin HEAD:dev",
        "git push origin HEAD:refs/heads/dev",
        "git push origin HEAD:work HEAD:dev",
    ],
)
def test_a_typed_dev_push_observes_the_same_outside_file_as_land(work: Landing, command: str) -> None:
    work.shell_edit("power/generator.txt")
    work.judge()
    expected = work.rows()[0]
    typed_push(work, command)
    rows = work.rows()
    assert len(rows) == 2
    assert (rows[1]["gate"], rows[1]["kind"], rows[1]["reason"]) == (
        expected["gate"],
        expected["kind"],
        expected["reason"],
    )
    assert "power/generator.txt" in rows[1]["reason"]
    if command == "git push origin HEAD:dev" and (folder := os.environ.get("PROOF_REPORT_DIR")):
        report = Path(folder) / "typed-push-scope.jsonl"
        report.parent.mkdir(parents=True, exist_ok=True)
        report.write_text(json.dumps(rows[1], sort_keys=True) + "\n")


@pytest.mark.feature("typed-push-landing-scope")
@pytest.mark.parametrize("key", ["command", "cmd"])
@pytest.mark.parametrize("directory", ["git", "shell"])
def test_a_typed_dev_push_checks_the_resolved_repository(work: Landing, key: str, directory: str) -> None:
    work.shell_edit("power/generator.txt")
    root = shlex.quote(str(work.root))
    command = f"git -C {root} push origin HEAD:dev" if directory == "git" else f"cd {root} && git push origin HEAD:dev"
    typed_push(work, command, key=key, cwd=work.root.parent)
    rows = work.rows()
    assert len(rows) == 1
    assert (rows[0]["gate"], rows[0]["kind"]) == ("build-land", "observe")
    assert "power/generator.txt" in rows[0]["reason"]


@pytest.mark.feature("typed-push-landing-scope")
def test_a_typed_push_with_an_implicit_dev_destination_observes_scope(work: Landing) -> None:
    git(work.root, "config", "branch.work.remote", "origin")
    git(work.root, "config", "branch.work.merge", "refs/heads/dev")
    git(work.root, "config", "remote.origin.url", "https://example.invalid/repo.git")
    git(work.root, "config", "remote.origin.fetch", "+refs/heads/*:refs/remotes/origin/*")
    git(work.root, "config", "push.default", "upstream")
    work.shell_edit("power/generator.txt")
    typed_push(work, "git push")
    assert len(work.rows()) == 1
    assert "power/generator.txt" in work.rows()[0]["reason"]


@pytest.mark.feature("typed-push-landing-scope")
def test_a_typed_dev_push_without_a_trace_is_allowed_and_observed(work: Landing) -> None:
    (work.folder / trace_plan.PLAN).unlink()
    (work.folder / trace_plan.VERDICT).unlink()
    work.shell_edit("power/generator.txt")
    typed_push(work, "git push origin HEAD:dev")
    assert len(work.rows()) == 1
    assert (work.rows()[0]["gate"], work.rows()[0]["kind"]) == ("build-land", "observe")


@pytest.mark.feature("typed-push-landing-scope")
def test_a_typed_dev_push_of_traced_work_has_no_scope_finding(work: Landing) -> None:
    work.shell_edit("light/lamp.txt")
    typed_push(work, "git push origin HEAD:dev")
    assert work.rows() == []


@pytest.mark.feature("typed-push-landing-scope")
@pytest.mark.parametrize(
    "command", ["git push origin HEAD:work", "git push --dry-run origin HEAD:dev", "git push origin :dev"]
)
def test_other_pushes_do_not_check_landing_scope(work: Landing, command: str) -> None:
    work.shell_edit("power/generator.txt")
    typed_push(work, command)
    assert work.rows() == []


@pytest.mark.feature("typed-push-landing-scope")
@pytest.mark.parametrize("source_kind", ["branch", "sha"])
def test_a_typed_dev_push_checks_its_source_instead_of_head(work: Landing, source_kind: str) -> None:
    work.shell_edit("power/generator.txt")
    source = git(work.root, "rev-parse", "HEAD")
    git(work.root, "branch", "outside", source)
    git(work.root, "checkout", "-qb", "inside", "origin/dev")
    if source_kind == "branch":
        source = "outside"
    typed_push(work, f"git push origin {source}:dev")
    rows = work.rows()
    assert len(rows) == 1
    assert (rows[0]["gate"], rows[0]["kind"]) == ("build-land", "observe")
    assert "power/generator.txt" in rows[0]["reason"]


@pytest.mark.feature("typed-push-landing-scope")
def test_a_typed_dev_push_does_not_attribute_other_head_changes_to_its_source(work: Landing) -> None:
    work.shell_edit("light/lamp.txt")
    git(work.root, "branch", "traced", "HEAD")
    work.shell_edit("power/generator.txt")
    typed_push(work, "git push origin traced:dev")
    assert work.rows() == []
