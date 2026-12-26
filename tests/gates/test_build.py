"""The build gate: a swarm engineer or CI agent edits and commits only inside its traced plan and task territory."""

import hashlib
import json
import os
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from hooks import config
from hooks.context import serena_binding
from scripts.gates import entry
from scripts.gates.base import Call, Gate, Who
from scripts.gates.build import BuildGate, refusal, task_territory, within
from scripts.gates.verdicts import Verdicts
from scripts.swarm import trace_plan
from scripts.swarm_ledger import ledger_workspace
from tests.swarm_ledger import legacy_page

ME, SLUG, TASK = "engineer@100001-0001", "sw", "t1"
DOGHOUSE = (
    "- walls and roof | doghouse/frame, doghouse/roof | the house needs a shell\n"
    "- a light over the door | doghouse/light | the dog sleeps there at night\n"
    "- a diesel generator | power/generator | it powers the light\n"
)


@pytest.fixture
def world(tmp_path):
    repo = tmp_path / "repo"
    (repo / ".git").mkdir(parents=True)
    folder = ledger_workspace.folder(SLUG, TASK)
    folder.mkdir(parents=True)
    ledgers = tmp_path / "ledgers"
    ledgers.mkdir()
    gate = BuildGate(environ={"LEDGER_DIR": str(ledgers)})

    def plan(text=DOGHOUSE, verdict="pass", kept=(True, True, False), reasons=(), stale=False):
        (folder / trace_plan.PLAN).write_text(text)
        pieces = trace_plan.parse(text, TASK)
        rows = [
            {"what": p.what, "areas": list(p.areas), "why": p.why, "probability": None, "kept": k}
            for p, k in zip(pieces, kept, strict=False)
        ]
        digest = "stale" if stale else trace_plan.plan_hash(pieces, {})
        record = {"verdict": verdict, "plan_hash": digest, "pieces": rows, "reasons": list(reasons)}
        (folder / trace_plan.VERDICT).write_text(json.dumps(record))

    def territory(*areas):
        doc = {"tasks": [{"id": TASK, "territory": list(areas)}, {"id": "t2", "territory": ["elsewhere"]}]}
        legacy_page.store(ledgers, SLUG, doc)

    def decide(tool="Edit", name=ME, cwd=None, task=TASK, swarm=SLUG, **tool_input):
        call = Call(tool=tool, tool_input=tool_input, cwd=str(cwd or repo))
        return gate.decide(call, Who(name=name, swarm=swarm, task=task), Verdicts(SLUG, "build", tmp_path / "gates"))

    def rows():
        path = tmp_path / "gates" / SLUG / "gates" / "log.jsonl"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []

    class World:
        pass

    w = World()
    w.repo, w.folder, w.home, w.plan, w.territory, w.decide, w.rows = (
        repo,
        folder,
        Path.home(),
        plan,
        territory,
        decide,
        rows,
    )
    return w


def edit(world, rel, **extra):
    return world.decide(file_path=str(world.repo / rel), **extra)


@pytest.mark.parametrize("field", ["title", "description"])
def test_task_text_rewrite_requires_a_fresh_trace(world, field):
    task = {"id": TASK, "title": "Build the doghouse", "description": "Keep the dog warm"}
    doc = {"tasks": [task]}
    legacy_page.store(world.repo.parent / "ledgers", SLUG, doc)
    world.plan()
    pieces = trace_plan.parse(DOGHOUSE, TASK)
    record = trace_plan.load(world.folder)
    record["plan_hash"] = trace_plan.plan_hash(pieces, trace_plan.intent(doc, TASK))
    trace_plan.save(world.folder, record)
    assert edit(world, "doghouse/light/lamp.py").allowed
    task[field] += " rewritten"
    legacy_page.store(world.repo.parent / "ledgers", SLUG, doc)
    decision = edit(world, "doghouse/light/lamp.py")
    assert not decision.allowed
    assert "no verdict for its current text" in decision.reason
    record["plan_hash"] = trace_plan.plan_hash(pieces, trace_plan.intent(doc, TASK))
    trace_plan.save(world.folder, record)
    assert edit(world, "doghouse/light/lamp.py").allowed


class TestMatches:
    @pytest.mark.parametrize(
        ("tool", "tool_input"),
        [
            ("Edit", {"file_path": "/x"}),
            ("Write", {"file_path": "/x"}),
            ("MultiEdit", {"file_path": "/x"}),
            ("NotebookEdit", {"notebook_path": "/x"}),
            ("mcp__serena__replace_symbol_body", {"relative_path": "a.py"}),
            ("mcp__serena__insert_after_symbol", {"relative_path": "a.py"}),
            ("mcp__serena__replace_in_files", {"relative_path": "a.py"}),
            ("Bash", {"command": "git commit -m probe"}),
            ("Bash", {"command": "cd /x && git -C y commit -am probe"}),
        ],
    )
    def test_edits_and_commits_match(self, tool, tool_input):
        assert BuildGate().matches(Call(tool=tool, tool_input=tool_input))

    @pytest.mark.parametrize(
        ("tool", "tool_input"),
        [
            ("Read", {"file_path": "/x"}),
            ("mcp__serena__find_symbol", {"relative_path": "a.py"}),
            ("Bash", {"command": "git status"}),
            ("Bash", {"command": "echo commit"}),
            ("Bash", {"command": "git log --grep commit"}),
        ],
    )
    def test_reads_and_other_commands_do_not(self, tool, tool_input):
        assert not BuildGate().matches(Call(tool=tool, tool_input=tool_input))

    def test_it_is_a_gate_registered_at_the_entry_point_and_observes_first(self):
        assert isinstance(BuildGate(), Gate)
        assert entry.GATES["build"].default_mode == "observe"


class TestWhoIsGated:
    def test_an_unpinned_session_a_master_a_planner_and_a_taskless_agent_pass(self, world):
        assert world.decide(file_path=str(world.repo / "x.py"), swarm="").allowed
        assert world.decide(file_path=str(world.repo / "x.py"), name="master@100001-0001").allowed
        assert world.decide(file_path=str(world.repo / "x.py"), name="planner@100001-0001").allowed
        assert world.decide(file_path=str(world.repo / "x.py"), task="").allowed

    def test_a_ci_agent_is_gated_like_an_engineer(self, world):
        assert not world.decide(file_path=str(world.repo / "x.py"), name="ci@100001-0001").allowed


class TestPlanState:
    def test_an_edit_before_any_plan_is_refused_with_the_trace_command(self, world):
        decision = edit(world, "doghouse/light/lamp.py")
        assert not decision.allowed
        assert str(world.folder / "plan.md") in decision.reason
        assert f"agentihooks swarm {SLUG} trace-plan" in decision.reason

    def test_a_plan_that_does_not_parse_is_refused_with_the_parse_error(self, world):
        (world.folder / "plan.md").write_text("- what | areas\n")
        decision = edit(world, "doghouse/light/lamp.py")
        assert not decision.allowed
        assert "plan line 1 is not a piece" in decision.reason

    def test_a_plan_changed_since_its_verdict_is_refused(self, world):
        world.plan(stale=True)
        decision = edit(world, "doghouse/light/lamp.py")
        assert not decision.allowed
        assert "no verdict for its current text" in decision.reason
        assert f"agentihooks swarm {SLUG} trace-plan" in decision.reason

    def test_a_failed_plan_is_refused_with_its_reasons(self, world):
        world.plan(verdict="fail", reasons=["2 of 3 pieces are off the task intent, more than half"])
        decision = edit(world, "doghouse/light/lamp.py")
        assert not decision.allowed
        assert "2 of 3 pieces are off the task intent" in decision.reason

    def test_an_unchecked_plan_lets_every_edit_through_counted(self, world):
        world.plan(verdict="unchecked", kept=(True, True, True))
        assert edit(world, "anywhere/else.py").allowed
        assert [(r["gate"], r["kind"], r["agent"], r["task"]) for r in world.rows()] == [("build", "count", ME, TASK)]


class TestAreas:
    def test_the_generator_area_is_refused_and_the_light_area_allowed(self, world):
        world.plan()
        assert edit(world, "doghouse/light/lamp.py").allowed
        assert edit(world, "doghouse/frame").allowed
        denied = edit(world, "power/generator/diesel.py")
        assert not denied.allowed
        assert "power/generator/diesel.py" in denied.reason
        assert "doghouse/frame, doghouse/roof, doghouse/light" in denied.reason

    def test_the_shared_clearance_file_is_always_allowed_and_nothing_beside_it(self, world):
        world.plan()
        assert edit(world, "mutation-cleared.txt").allowed
        assert edit(world, "mutation-clearances/ruling.json").allowed
        assert not edit(world, "mutation-clearances.bak/ruling.json").allowed
        assert not edit(world, "scripts/mutation-clearances/ruling.json").allowed
        assert not edit(world, "mutation-cleared.txt.bak").allowed
        assert not edit(world, "scripts/mutation-cleared.txt").allowed
        assert not edit(world, "power/generator/diesel.py").allowed

    def test_a_kept_clearance_piece_passes_the_gate_and_a_cut_area_is_refused(self, world):
        plan = DOGHOUSE + "- append the rulings | mutation-cleared.txt | the mutation gate reads them\n"
        world.plan(plan, kept=(True, True, False, True))
        assert edit(world, "mutation-cleared.txt").allowed
        assert not edit(world, "power/generator/diesel.py").allowed

    def test_a_sibling_whose_name_extends_an_area_is_outside_it(self, world):
        world.plan()
        assert not edit(world, "doghouse/lightning.py").allowed

    def test_the_task_territory_widens_the_kept_areas(self, world):
        world.plan()
        world.territory("./power/", "docs")
        assert edit(world, "power/generator/diesel.py").allowed
        assert edit(world, "docs/x.md").allowed
        assert not edit(world, "elsewhere/x.py").allowed

    def test_the_work_folder_the_scratchpad_and_files_outside_git_are_exempt(self, world):
        assert world.decide(file_path=str(world.folder / "plan.md")).allowed
        assert world.decide(file_path=str(world.home / "scratchpad" / "me" / "notes.md")).allowed
        assert world.decide(file_path=str(world.home / "loose" / "file.py")).allowed

    def test_a_relative_path_resolves_against_the_call_directory(self, world):
        world.plan()
        assert world.decide(file_path="lamp.py", cwd=world.repo / "doghouse" / "light").allowed
        assert not world.decide(file_path="../../power/x.py", cwd=world.repo / "doghouse" / "light").allowed

    def test_a_notebook_edit_reads_its_notebook_path(self, world):
        world.plan()
        assert not world.decide(tool="NotebookEdit", notebook_path=str(world.repo / "power" / "n.ipynb")).allowed

    def test_serena_relative_paths_are_repo_relative(self, world):
        world.plan()
        assert world.decide(tool="mcp__serena__replace_symbol_body", relative_path="doghouse/light/lamp.py").allowed
        assert not world.decide(tool="mcp__serena__replace_content", relative_path="./power/x.py").allowed
        assert not world.decide(tool="mcp__serena__replace_in_files", relative_path="").allowed
        assert world.decide(tool="mcp__serena__replace_in_files", relative_path="", dry_run=True).allowed

    def test_a_codex_patch_checks_every_file_it_names(self, world):
        world.plan()
        patch = (
            "*** Begin Patch\n*** Update File: doghouse/light/lamp.py\n@@\n-a\n+b\n"
            "*** Add File: power/generator/diesel.py\n+x\n*** End Patch\n"
        )
        denied = world.decide(file_path="doghouse/light/lamp.py", content=patch)
        assert not denied.allowed
        assert "power/generator/diesel.py" in denied.reason
        assert world.decide(file_path="doghouse/light/lamp.py", content=patch.split("*** Add")[0]).allowed


def git(repo, *args):
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


@pytest.fixture
def staged(world):
    import shutil

    shutil.rmtree(world.repo / ".git")
    git(world.repo, "init", "-q")
    git(world.repo, "config", "user.email", "t@t")
    git(world.repo, "config", "user.name", "t")
    for rel in ("doghouse/light/lamp.py", "power/generator/diesel.py"):
        (world.repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (world.repo / rel).write_text("a\n")
    git(world.repo, "add", "doghouse/light/lamp.py", "power/generator/diesel.py")
    git(world.repo, "commit", "-qm", "base")
    world.plan()
    return world


class TestCommit:
    def test_a_commit_of_staged_files_inside_the_areas_passes(self, staged):
        (staged.repo / "doghouse/light/lamp.py").write_text("b\n")
        git(staged.repo, "add", "doghouse/light/lamp.py")
        assert staged.decide(tool="Bash", command='git commit -m "light it"').allowed

    def test_a_staged_file_outside_the_areas_is_refused(self, staged):
        (staged.repo / "power/generator/diesel.py").write_text("b\n")
        git(staged.repo, "add", "power/generator/diesel.py")
        denied = staged.decide(tool="Bash", command="git commit -m fuel")
        assert not denied.allowed
        assert "power/generator/diesel.py" in denied.reason

    def test_commit_all_counts_tracked_changes_that_are_not_staged(self, staged):
        (staged.repo / "power/generator/diesel.py").write_text("b\n")
        assert staged.decide(tool="Bash", command="git commit -m fuel").allowed
        assert not staged.decide(tool="Bash", command="git commit -am fuel").allowed
        assert not staged.decide(tool="Bash", command="git commit --all -m fuel").allowed

    def test_the_commit_directory_follows_cd_and_dash_c(self, staged):
        (staged.repo / "power/generator/diesel.py").write_text("b\n")
        git(staged.repo, "add", "power/generator/diesel.py")
        elsewhere = staged.home
        assert not staged.decide(tool="Bash", command=f"cd {staged.repo} && git commit -m x", cwd=elsewhere).allowed
        assert not staged.decide(tool="Bash", command=f"git -C {staged.repo} commit -m x", cwd=elsewhere).allowed
        assert staged.decide(tool="Bash", command="git commit -m x", cwd=elsewhere).allowed


def merge_dev(staged: Any, on_dev: bool = True) -> Any:
    git(staged.repo, "checkout", "-q", "-b", "side")
    (staged.repo / "power/generator/diesel.py").write_text("dev\n")
    (staged.repo / ".github/workflows").mkdir(parents=True)
    (staged.repo / ".github/workflows/test.yml").write_text("dev\n")
    git(staged.repo, "add", "power/generator/diesel.py", ".github/workflows/test.yml")
    git(staged.repo, "commit", "-qm", "dev")
    git(staged.repo, "update-ref", "refs/remotes/origin/dev", "HEAD" if on_dev else "HEAD~1")
    git(staged.repo, "checkout", "-q", "-")
    (staged.repo / "doghouse/light/lamp.py").write_text("task\n")
    git(staged.repo, "commit", "-qam", "task")
    git(staged.repo, "merge", "-q", "--no-commit", "--no-ff", "side")
    return staged


class TestDevMerge:
    @pytest.mark.feature("build-gate-dev-merge-content")
    def test_a_dev_merge_commit_passes_when_only_dev_content_lies_outside_the_plan(self, staged: Any) -> None:
        merged = merge_dev(staged)
        assert merged.decide(tool="Bash", command="git commit --no-edit").allowed
        assert merged.decide(tool="Bash", command="git commit -a --no-edit").allowed

    @pytest.mark.feature("build-gate-dev-merge-content")
    def test_an_off_plan_edit_staged_inside_a_dev_merge_is_refused_alone(self, staged: Any) -> None:
        merged = merge_dev(staged)
        (merged.repo / "power/generator/fuel.py").write_text("task\n")
        git(merged.repo, "add", "power/generator/fuel.py")
        denied = merged.decide(tool="Bash", command="git commit --no-edit")
        assert not denied.allowed
        assert denied.reason.startswith("build gate: outside your traced plan: power/generator/fuel.py. ")

    @pytest.mark.feature("build-gate-dev-merge-content")
    def test_an_unstaged_off_plan_edit_inside_a_dev_merge_counts_only_for_commit_all(self, staged: Any) -> None:
        merged = merge_dev(staged)
        (merged.repo / "power/generator/diesel.py").write_text("task\n")
        denied = merged.decide(tool="Bash", command="git commit -a --no-edit")
        assert not denied.allowed
        assert denied.reason.startswith("build gate: outside your traced plan: power/generator/diesel.py. ")
        assert merged.decide(tool="Bash", command="git commit --no-edit").allowed

    @pytest.mark.feature("build-gate-dev-merge-content")
    def test_a_merge_of_a_commit_dev_does_not_hold_is_judged_whole(self, staged: Any) -> None:
        merged = merge_dev(staged, on_dev=False)
        denied = merged.decide(tool="Bash", command="git commit --no-edit")
        assert not denied.allowed
        assert denied.reason.startswith(
            "build gate: outside your traced plan: .github/workflows/test.yml, power/generator/diesel.py. "
        )

    @pytest.mark.feature("build-gate-dev-merge-content")
    def test_a_failed_diff_against_the_dev_merge_head_judges_every_file(self, staged: Any) -> None:
        merged = merge_dev(staged)
        tree = subprocess.run(
            ["git", "-C", str(merged.repo), "rev-parse", "MERGE_HEAD^{tree}"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout.strip()
        (merged.repo / ".git/objects" / tree[:2] / tree[2:]).unlink()
        git(merged.repo, "merge-base", "--is-ancestor", "MERGE_HEAD", "origin/dev")
        denied = merged.decide(tool="Bash", command="git commit --no-edit")
        assert not denied.allowed
        assert denied.reason.startswith(
            "build gate: outside your traced plan: .github/workflows/test.yml, power/generator/diesel.py. "
        )


CHARTS = "- bake the runner chart | antoncore/k8s/charts | the runners need it\n"
COLON_CHARTS = "- bake the runner chart | antoncore:k8s/charts | the runners need it\n"


@pytest.fixture
def antoncore(world):
    repo = world.repo.parent / "antoncore"
    (repo / "k8s" / "charts" / "runners").mkdir(parents=True)
    (repo / "k8s" / "charts" / "runners" / "smoke.sh").write_text("a\n")
    git(repo, "init", "-q")
    git(repo, "config", "user.email", "t@t")
    git(repo, "config", "user.name", "t")
    git(repo, "add", ".")
    git(repo, "commit", "-qm", "base")
    world.antoncore = repo
    return world


class TestRepositoryNamedAreas:
    @pytest.mark.feature("build-gate-repository-named-areas")
    def test_an_area_naming_the_repository_allows_an_edit_inside_it(self, antoncore):
        antoncore.plan(CHARTS, kept=(True,))
        assert antoncore.decide(file_path=str(antoncore.antoncore / "k8s/charts/runners/smoke.sh")).allowed
        assert not antoncore.decide(file_path=str(antoncore.antoncore / "k8s/other/smoke.sh")).allowed

    @pytest.mark.feature("build-gate-repository-named-areas")
    def test_an_area_naming_another_repository_does_not_match(self, antoncore):
        antoncore.plan(CHARTS, kept=(True,))
        denied = edit(antoncore, "k8s/charts/runners/smoke.sh")
        assert not denied.allowed
        assert "outside your traced plan: k8s/charts/runners/smoke.sh. " in denied.reason

    @pytest.mark.feature("build-gate-repository-named-areas")
    def test_a_worktree_of_the_repository_matches_by_the_repository_name(self, antoncore):
        antoncore.plan(CHARTS, kept=(True,))
        tree = antoncore.antoncore.parent / "wt-1"
        git(antoncore.antoncore, "worktree", "add", "-q", str(tree))
        assert antoncore.decide(file_path=str(tree / "k8s/charts/runners/smoke.sh")).allowed

    @pytest.mark.feature("build-gate-repository-named-areas")
    def test_a_commit_inside_the_repository_matches_its_named_area(self, antoncore):
        antoncore.plan(CHARTS, kept=(True,))
        (antoncore.antoncore / "k8s/charts/runners/smoke.sh").write_text("b\n")
        git(antoncore.antoncore, "add", ".")
        assert antoncore.decide(tool="Bash", command="git commit -m x", cwd=antoncore.antoncore).allowed

    @pytest.mark.feature("build-gate-repository-named-areas")
    def test_a_territory_naming_the_repository_widens_it(self, antoncore):
        antoncore.plan()
        antoncore.territory("antoncore/k8s/charts/")
        assert antoncore.decide(file_path=str(antoncore.antoncore / "k8s/charts/runners/smoke.sh")).allowed
        assert not edit(antoncore, "k8s/charts/runners/smoke.sh").allowed

    @pytest.mark.feature("build-gate-repository-named-areas")
    def test_a_plain_area_still_matches_inside_the_repository(self, antoncore):
        antoncore.plan("- the chart | k8s/charts | the runners need it\n", kept=(True,))
        assert antoncore.decide(file_path=str(antoncore.antoncore / "k8s/charts/runners/smoke.sh")).allowed

    @pytest.mark.feature("build-gate-repository-named-areas")
    def test_within_strips_only_the_edited_repository_name(self):
        assert within("k8s/charts/x", ["antoncore/k8s/charts"], "antoncore")
        assert not within("k8s/charts/x", ["antoncore/k8s/charts"], "other")
        assert not within("k8s/charts/x", ["antoncore/k8s/charts"], "")
        assert within("antoncore/k8s/charts/x", ["antoncore/k8s/charts"], "")

    @pytest.mark.feature("build-gate-repository-named-areas")
    def test_an_area_in_the_repository_colon_form_allows_an_edit_inside_it(self, antoncore: Any) -> None:
        antoncore.plan(COLON_CHARTS, kept=(True,))
        assert antoncore.decide(file_path=str(antoncore.antoncore / "k8s/charts/runners/smoke.sh")).allowed
        assert not antoncore.decide(file_path=str(antoncore.antoncore / "k8s/other/smoke.sh")).allowed
        assert not edit(antoncore, "k8s/charts/runners/smoke.sh").allowed

    @pytest.mark.feature("build-gate-repository-named-areas")
    def test_a_territory_in_the_repository_colon_form_widens_it(self, antoncore: Any) -> None:
        antoncore.plan()
        antoncore.territory("antoncore:k8s/charts/")
        assert antoncore.decide(file_path=str(antoncore.antoncore / "k8s/charts/runners/smoke.sh")).allowed
        assert not edit(antoncore, "k8s/charts/runners/smoke.sh").allowed

    @pytest.mark.feature("build-gate-repository-named-areas")
    def test_within_strips_the_edited_repository_colon_name(self) -> None:
        assert within("k8s/charts/x", ["antoncore:k8s/charts"], "antoncore")
        assert within("k8s/charts/x", ["antoncore:./k8s/charts/"], "antoncore")

    @pytest.mark.feature("build-gate-repository-named-areas")
    def test_within_keeps_colon_areas_of_other_repositories_apart(self) -> None:
        assert not within("k8s/charts/x", ["antoncore:k8s/charts"], "other")
        assert not within("k8s/charts/x", ["antoncore:k8s/charts"], "anton")
        assert not within("k8s/charts/x", ["antoncore-bundle:k8s/charts"], "antoncore")
        assert not within("k8s/charts/x", ["antoncore:k8s/charts"], "")

    @pytest.mark.feature("build-gate-repository-named-areas")
    def test_a_colon_area_matches_in_the_repository_trace_plan_names(self) -> None:
        pieces = trace_plan.parse(COLON_CHARTS, TASK)
        assert trace_plan.repositories(pieces) == ["antoncore"]
        assert within("k8s/charts/x", list(pieces[0].areas), "antoncore")
        assert not within("k8s/charts/x", list(pieces[0].areas), "other")


def activated(monkeypatch: pytest.MonkeyPatch, roots: dict[str, str]) -> list[tuple[str, str]]:
    seen: list[tuple[str, str]] = []

    def root_for(session_id: str, agent_id: str) -> str:
        seen.append((session_id, agent_id))
        return roots.get(agent_id) or roots.get("", "")

    monkeypatch.setattr("hooks.context.serena_binding.root_for", root_for)
    return seen


class TestSerenaRepositoryAreas:
    @pytest.fixture(autouse=True)
    def lookups(self, monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, str]]:
        return activated(monkeypatch, {})

    @staticmethod
    def admits(tmp_path: Path, call: Call) -> bool:
        gate = BuildGate(environ={"LEDGER_DIR": str(tmp_path / "ledgers")})
        who = Who(name=ME, swarm=SLUG, task=TASK)
        return gate.decide(call, who, Verdicts(SLUG, "build", tmp_path / "gates")).allowed

    @pytest.mark.feature("build-gate-serena-repository-areas")
    @pytest.mark.parametrize("separator", ["/", ":"])
    def test_call_directory_supplies_serena_repository(self, antoncore: Any, separator: str) -> None:
        antoncore.plan(f"- the chart | antoncore{separator}k8s/charts | the runners need it\n", kept=(True,))
        tool = "mcp__serena__replace_symbol_body"
        path = "k8s/charts/runners/smoke.py"
        assert not antoncore.decide(tool=tool, relative_path="k8s/other/smoke.py", cwd=antoncore.antoncore).allowed
        assert not antoncore.decide(tool=tool, relative_path=path, cwd=antoncore.repo).allowed
        assert antoncore.decide(tool=tool, relative_path=path, cwd=antoncore.antoncore / "k8s/charts").allowed

    @pytest.mark.feature("build-gate-serena-repository-areas")
    @pytest.mark.parametrize("separator", ["/", ":"])
    def test_serena_repository_territory_widens_the_plan(self, antoncore: Any, separator: str) -> None:
        antoncore.plan()
        antoncore.territory(f"antoncore{separator}k8s/charts")
        tool = "mcp__serena__replace_symbol_body"
        path = "k8s/charts/runners/smoke.py"
        assert not antoncore.decide(tool=tool, relative_path="k8s/other/smoke.py", cwd=antoncore.antoncore).allowed
        assert not antoncore.decide(tool=tool, relative_path=path, cwd=antoncore.repo).allowed
        assert antoncore.decide(tool=tool, relative_path=path, cwd=antoncore.antoncore).allowed

    @pytest.mark.feature("build-gate-serena-repository-areas")
    def test_active_parent_repository_takes_precedence(
        self, antoncore: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        seen = activated(monkeypatch, {"": str(antoncore.antoncore)})
        antoncore.plan(CHARTS, kept=(True,))
        for path, allowed in [("k8s/other/smoke.py", False), ("k8s/charts/runners/smoke.py", True)]:
            call = Call(
                tool="mcp__serena__replace_symbol_body",
                tool_input={"relative_path": path},
                cwd=str(antoncore.repo),
                session="activated-session",
            )
            assert self.admits(tmp_path, call) is allowed
        assert seen == [("activated-session", ""), ("activated-session", "")]

    @pytest.mark.feature("build-gate-serena-repository-areas")
    def test_a_sub_agent_activation_names_its_own_repository(
        self, antoncore: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        seen = activated(monkeypatch, {"": str(antoncore.repo), "sub-agent": str(antoncore.antoncore)})
        antoncore.plan(CHARTS, kept=(True,))
        payload = {
            "tool_name": "mcp__serena__replace_symbol_body",
            "tool_input": {"relative_path": "k8s/charts/runners/smoke.py"},
            "cwd": str(antoncore.repo),
            "session_id": "activated-session",
        }
        assert not self.admits(tmp_path, Call.from_payload(payload))
        assert self.admits(tmp_path, Call.from_payload({**payload, "agent_id": "sub-agent"}))
        assert seen == [("activated-session", ""), ("activated-session", "sub-agent")]

    @pytest.mark.feature("build-gate-serena-repository-areas")
    def test_serena_worktree_uses_the_repository_name(self, antoncore: Any) -> None:
        antoncore.plan(CHARTS, kept=(True,))
        tree = antoncore.antoncore.parent / "serena-worktree"
        git(antoncore.antoncore, "worktree", "add", "-q", str(tree))
        assert antoncore.decide(
            tool="mcp__serena__replace_symbol_body",
            relative_path="k8s/charts/runners/smoke.py",
            cwd=tree,
        ).allowed

    @pytest.mark.feature("build-gate-serena-repository-areas")
    @pytest.mark.parametrize("cwd", ["", "/nonexistent/outside-git"])
    def test_unknown_repository_keeps_the_relative_scope(self, antoncore: Any, cwd: str) -> None:
        call = Call(
            tool="mcp__serena__replace_symbol_body",
            tool_input={"relative_path": "./doghouse/light/lamp.py"},
            cwd=cwd,
        )
        assert BuildGate().touched(call, antoncore.folder) == [("", "doghouse/light/lamp.py")]

    @pytest.mark.feature("build-gate-serena-repository-areas")
    def test_serena_dry_run_does_not_resolve_a_repository(self, antoncore: Any, lookups: list[tuple[str, str]]) -> None:
        call = Call(tool="mcp__serena__replace_in_files", tool_input={"dry_run": True})
        assert BuildGate().touched(call, antoncore.folder) == []
        assert lookups == []


class TestSerenaRepositoryWithoutRedis:
    @pytest.fixture(autouse=True)
    def no_redis(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.setattr("scripts.swarm.store.shared_client", lambda: None)

    @staticmethod
    def admits(tmp_path: Path, cwd: Path, path: str, session: str, agent: str = "") -> bool:
        call = Call(
            tool="mcp__serena__replace_symbol_body",
            tool_input={"relative_path": path},
            cwd=str(cwd),
            session=session,
            agent=agent,
        )
        return TestSerenaRepositoryAreas.admits(tmp_path, call)

    @staticmethod
    def activate(session: str, project: Path, agent: str = "") -> None:
        activation = {
            "tool_name": "mcp__serena__activate_project",
            "tool_input": {"project": str(project)},
            "session_id": session,
            "agent_id": agent,
        }
        assert serena_binding.rewrite(activation) is None

    @staticmethod
    def doghouse(tmp_path: Path) -> Path:
        repo = tmp_path / "doghouse"
        repo.mkdir()
        git(repo, "init", "-q")
        return repo

    @pytest.mark.feature("build-gate-serena-repository-without-redis")
    def test_a_session_without_an_activation_keeps_the_call_directory(self, antoncore: Any, tmp_path: Path) -> None:
        antoncore.plan(CHARTS, kept=(True,))
        path = "k8s/charts/runners/smoke.py"
        assert self.admits(tmp_path, antoncore.antoncore, path, "quiet-session")
        assert not self.admits(tmp_path, antoncore.repo, path, "quiet-session")

    @pytest.mark.feature("build-gate-serena-repository-without-redis")
    @pytest.mark.parametrize("separator", ["/", ":"])
    def test_an_activated_worktree_of_another_repository_names_that_repository(
        self, antoncore: Any, tmp_path: Path, separator: str
    ) -> None:
        antoncore.plan(f"- the chart | antoncore{separator}k8s/charts | the runners need it\n", kept=(True,))
        tree = antoncore.antoncore.parent / "hive-worktree"
        git(antoncore.antoncore, "worktree", "add", "-q", str(tree))
        self.activate("hive-session", tree)
        assert self.admits(tmp_path, antoncore.repo, "k8s/charts/runners/smoke.py", "hive-session")
        assert not self.admits(tmp_path, antoncore.repo, "k8s/other/smoke.py", "hive-session")
        assert not self.admits(tmp_path, antoncore.repo, "k8s/charts/runners/smoke.py", "other-session")

    @pytest.mark.feature("build-gate-serena-repository-without-redis")
    def test_the_last_activation_of_a_session_names_the_repository(
        self, antoncore: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.setattr("hooks.config.AGENTIHOOKS_HOME", tmp_path / "fresh" / "home")
        antoncore.plan(CHARTS, kept=(True,))
        doghouse = self.doghouse(tmp_path)
        path = "k8s/charts/runners/smoke.py"
        for project, allowed in [(antoncore.antoncore, True), (doghouse, False), (antoncore.antoncore, True)]:
            self.activate("hive-session", project)
            assert self.admits(tmp_path, antoncore.repo, path, "hive-session") is allowed

    @pytest.mark.feature("build-gate-serena-repository-without-redis")
    def test_a_sub_agent_activation_names_its_own_repository_and_others_keep_the_parent(
        self, antoncore: Any, tmp_path: Path
    ) -> None:
        antoncore.plan(CHARTS, kept=(True,))
        self.activate("hive-session", antoncore.antoncore)
        self.activate("hive-session", self.doghouse(tmp_path), agent="sub-agent")
        path = "k8s/charts/runners/smoke.py"
        assert self.admits(tmp_path, antoncore.repo, path, "hive-session")
        assert not self.admits(tmp_path, antoncore.repo, path, "hive-session", agent="sub-agent")
        assert self.admits(tmp_path, antoncore.repo, path, "hive-session", agent="quiet-agent")

    @pytest.mark.feature("build-gate-serena-repository-without-redis")
    def test_a_redis_binding_comes_before_the_kept_activation(
        self, antoncore: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        antoncore.plan(CHARTS, kept=(True,))
        self.activate("hive-session", self.doghouse(tmp_path))
        activated(monkeypatch, {"": str(antoncore.antoncore)})
        assert self.admits(tmp_path, antoncore.repo, "k8s/charts/runners/smoke.py", "hive-session")

    @pytest.mark.feature("build-gate-serena-repository-without-redis")
    def test_a_kept_activation_older_than_seven_days_is_pruned_when_another_session_activates(
        self, antoncore: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        antoncore.plan(CHARTS, kept=(True,))
        now = int(time.time())
        monkeypatch.setattr(serena_binding, "time", SimpleNamespace(time=lambda: now))
        week = 7 * 24 * 3600

        def kept(session: str) -> Path:
            digest = hashlib.sha256(f"{session}\n".encode()).hexdigest()
            return config.AGENTIHOOKS_HOME / "serena_root" / f"{digest}.root"

        for session, age in [("stale-session", week + 1), ("boundary-session", week)]:
            self.activate(session, antoncore.antoncore)
            os.utime(kept(session), (now - age, now - age))
        self.activate("hive-session", antoncore.antoncore)
        assert not kept("stale-session").exists()
        assert kept("hive-session").read_text(encoding="utf-8") == str(antoncore.antoncore.resolve())
        path = "k8s/charts/runners/smoke.py"
        assert not self.admits(tmp_path, antoncore.repo, path, "stale-session")
        assert self.admits(tmp_path, antoncore.repo, path, "boundary-session")

    @pytest.mark.feature("build-gate-serena-repository-without-redis")
    def test_a_kept_activation_removed_during_the_prune_still_keeps_the_new_one(
        self, antoncore: Any, tmp_path: Path
    ) -> None:
        antoncore.plan(CHARTS, kept=(True,))
        folder = config.AGENTIHOOKS_HOME / "serena_root"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / "removed.root").symlink_to(folder / "gone")
        self.activate("hive-session", antoncore.antoncore)
        assert self.admits(tmp_path, antoncore.repo, "k8s/charts/runners/smoke.py", "hive-session")


class TestTerritory:
    def test_a_missing_ledger_or_task_reads_as_no_territory(self, tmp_path):
        assert task_territory(tmp_path, SLUG, TASK) == []
        (tmp_path / f"{SLUG}.json").write_text("{not json")
        assert task_territory(tmp_path, SLUG, TASK) == []
        (tmp_path / f"{SLUG}.json").write_text("{}")
        assert task_territory(tmp_path, SLUG, TASK) == []
        (tmp_path / f"{SLUG}.json").write_text(json.dumps({"tasks": [{"id": "t2", "territory": ["a"]}]}))
        assert task_territory(tmp_path, SLUG, TASK) == []


def test_the_refusal_names_the_files_the_areas_and_both_ways_forward():
    who = Who(name=ME, swarm=SLUG, task=TASK)
    text = refusal(who, [f"f{i}.py" for i in range(7)], ["a", "b"], "/w/plan.md")
    assert "f0.py, f1.py, f2.py, f3.py, f4.py and 2 more" in text
    assert "Kept areas and territory: a, b" in text
    assert f"agentihooks swarm {SLUG} trace-plan" in text
    assert f"agentihooks api --slug {SLUG} --as {ME} followup add" in text


def test_the_refusal_lists_up_to_five_files_whole_and_says_none_for_no_areas():
    who = Who(name=ME, swarm=SLUG, task=TASK)
    text = refusal(who, [f"f{i}.py" for i in range(5)], [], "/w/plan.md")
    assert "outside your traced plan: f0.py, f1.py, f2.py, f3.py, f4.py. Kept areas and territory: none. " in text
    assert "append a piece to /w/plan.md, one piece per line: - what | area, area | why, and run" in text


@pytest.mark.parametrize(
    ("command", "found"),
    [
        ("echo commit; git -C", False),
        ("echo commit; git -c", False),
        ("A=1; git commit -m x", True),
        ("git -c a=b commit", True),
    ],
)
def test_trailing_options_and_assignments_parse(command, found):
    assert BuildGate().matches(Call(tool="Bash", tool_input={"command": command})) == found


class TestMore:
    def test_failed_reasons_are_joined_with_and(self, world):
        world.plan(verdict="fail", reasons=["one reason", "another reason"])
        assert "the plan failed its trace: one reason and another reason. Revise plan.md" in edit(world, "a.py").reason

    def test_the_plan_parses_with_the_task_id_like_trace_plan(self, world):
        task = "abc123def456abcd"
        folder = ledger_workspace.folder(SLUG, task)
        folder.mkdir(parents=True)
        (folder / "plan.md").write_text(DOGHOUSE)
        legacy_page.store(world.repo.parent / "ledgers", SLUG, {})
        assert "no verdict for its current text" in world.decide(file_path=str(world.repo / "a.py"), task=task).reason

    def test_registered_doctor_task_plan_allows_editing_kept_area(self, world):
        task = "fx-8be892c4-code"
        world.plan()
        folder = ledger_workspace.folder(SLUG, task)
        folder.mkdir(parents=True)
        (folder / trace_plan.PLAN).write_text(DOGHOUSE)
        (folder / trace_plan.VERDICT).write_text((world.folder / trace_plan.VERDICT).read_text())
        ledgers = world.repo.parent / "ledgers"
        legacy_page.store(ledgers, SLUG, {"tasks": [{"id": task}]})
        result = world.decide(file_path=str(world.repo / "doghouse/frame/a.py"), task=task)
        assert result.allowed, result.reason

    def test_the_plan_parses_with_the_swarm_task_ids(self, world):
        other = "fx-8be892c4-code"
        doc = {"tasks": [{"id": TASK}, {"id": other}]}
        legacy_page.store(world.repo.parent / "ledgers", SLUG, doc)
        world.plan()
        text = f"- walls once {other} lands | doghouse/frame | the house needs a shell\n"
        (world.folder / trace_plan.PLAN).write_text(text)
        pieces = trace_plan.parse(text, TASK, (TASK, other))
        record = trace_plan.load(world.folder)
        record["plan_hash"] = trace_plan.plan_hash(pieces, trace_plan.intent(doc, TASK))
        trace_plan.save(world.folder, record)
        result = edit(world, "doghouse/frame/a.py")
        assert result.allowed, result.reason

    def test_the_unchecked_count_names_the_tool_and_the_paths(self, world):
        world.plan(verdict="unchecked", kept=(True, True, True))
        patch = "*** Begin Patch\n*** Add File: a.py\n+x\n*** Add File: b.py\n+x\n*** End Patch\n"
        assert world.decide(content=patch).allowed
        row = world.rows()[0]
        assert (row["tool"], row["reason"]) == ("Edit", "unchecked plan, edit allowed: a.py, b.py")

    def test_the_generator_refusal_names_the_plan_file(self, world):
        world.plan()
        assert str(world.folder / "plan.md") in edit(world, "power/generator/diesel.py").reason

    def test_an_area_keeps_its_letters_when_its_slash_is_trimmed(self, world):
        world.plan()
        world.territory("tools/MAX/")
        assert edit(world, "tools/MAX/a.py").allowed

    def test_the_territory_defaults_to_the_development_ledger_folder(self, world):
        world.plan()
        ledgers = Path.home() / "development-ledger"
        ledgers.mkdir()
        legacy_page.store(ledgers, SLUG, {"tasks": [{"id": TASK, "territory": ["power"]}]})
        call = Call(tool="Edit", tool_input={"file_path": str(world.repo / "power/x.py")}, cwd=str(world.repo))
        state = Verdicts(SLUG, "build", Path.home() / "gates")
        decision = BuildGate(environ={}).decide(call, Who(name=ME, swarm=SLUG, task=TASK), state)
        assert decision.allowed

    def test_the_work_folder_and_scratchpad_are_exempt_inside_a_git_tree(self, world):
        (world.home / ".git").mkdir()
        assert world.decide(file_path=str(world.folder / "notes.md")).allowed
        assert world.decide(file_path=str(world.home / "scratchpad" / "me" / "notes.md")).allowed
        assert not world.decide(file_path=str(world.home / "elsewhere" / "notes.md")).allowed

    def test_a_patch_checks_files_after_an_exempt_one(self, world):
        world.plan()
        patch = (
            f"*** Begin Patch\n*** Add File: {world.home / 'scratchpad' / 'x.md'}\n+x\n"
            "*** Add File: power/generator/diesel.py\n+x\n*** End Patch\n"
        )
        assert not world.decide(content=patch).allowed

    def test_an_edit_naming_no_file_passes(self, world):
        assert world.decide(content="x").allowed


class TestCommitParsing:
    @pytest.mark.parametrize(
        "command",
        [
            "git -c user.name=x commit -m y",
            "git --no-pager commit -m y",
            "echo hi && git commit -m y",
            "A=1; git commit -m y",
            "git add doghouse/light/lamp.py && git commit -m y",
        ],
    )
    def test_the_commit_is_found_past_options_and_other_commands(self, staged, command):
        (staged.repo / "power/generator/diesel.py").write_text("b\n")
        git(staged.repo, "add", "power/generator/diesel.py")
        assert not staged.decide(tool="Bash", command=command).allowed

    def test_a_later_commit_in_the_same_command_is_checked(self, staged):
        (staged.repo / "power/generator/diesel.py").write_text("b\n")
        git(staged.repo, "add", "power/generator/diesel.py")
        command = f"git -C {staged.home} commit -m a; git commit -m b"
        assert not staged.decide(tool="Bash", command=command).allowed

    def test_every_staged_name_is_listed_whole(self, staged):
        for rel in ("power/generator/big tank.py", "power/x.py"):
            (staged.repo / rel).write_text("b\n")
            git(staged.repo, "add", rel)
        reason = staged.decide(tool="Bash", command="git commit -m y").reason
        assert "outside your traced plan: power/generator/big tank.py, power/x.py." in reason

    def test_a_bare_cd_and_a_tilde_go_home(self, staged):
        home = staged.home
        git(home, "init", "-q")
        (home / "power").mkdir()
        (home / "power" / "a.py").write_text("a\n")
        git(home, "add", "power/a.py")
        assert not staged.decide(tool="Bash", command="cd && git commit -m y").allowed
        assert not staged.decide(tool="Bash", command="cd ~ && git commit -m y").allowed
        assert staged.decide(tool="Bash", command="git commit -m y").allowed


@pytest.mark.feature("reviewer-worker-gates")
@pytest.mark.parametrize("lane", ["eng", "ci", "review"])
def test_worker_lanes_cannot_edit_outside_their_plan(world: Any, monkeypatch: pytest.MonkeyPatch, lane: str) -> None:
    monkeypatch.setattr("scripts.gates.build.naming.lane_of", lambda name: lane)
    assert not world.decide(file_path=str(world.repo / "x.py")).allowed
