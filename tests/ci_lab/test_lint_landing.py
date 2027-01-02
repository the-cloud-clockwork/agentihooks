from __future__ import annotations

import copy
import os
import subprocess
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from scripts.ci_lab import lint_landing
from scripts.swarm.store import SwarmError

WORKFLOW = """jobs:
  lint:
    steps:
      - name: Check dead code
        run: python -m scripts.dead_code --base "$RUNNER_TEMP/base" --head "$GITHUB_WORKSPACE"
"""


def git(root: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=root, check=True, capture_output=True, text=True).stdout.strip()


def write(root: Path, name: str, text: str) -> None:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def commit(root: Path, message: str) -> str:
    git(root, "add", ".")
    git(root, "commit", "-qm", message)
    return git(root, "rev-parse", "HEAD")


@pytest.fixture
def repository(tmp_path: Path) -> tuple[Path, str]:
    git(tmp_path, "init", "-q", "-b", "dev")
    git(tmp_path, "config", "user.name", "CI fixture")
    git(tmp_path, "config", "user.email", "ci@example.invalid")
    git(tmp_path, "remote", "add", "origin", "https://github.com/example/repo.git")
    write(tmp_path, ".github/workflows/test.yml", WORKFLOW)
    write(tmp_path, ".github/input-keys.json", "{}")
    write(tmp_path, "scripts/__init__.py", "")
    write(tmp_path, "scripts/dead_code.py", "from scripts import scan\nALLOWLIST = 'tests/DEAD_CODE_ALLOWLIST.json'\n")
    write(tmp_path, "scripts/scan.py", "def findings() -> int:\n    return 7\n")
    write(tmp_path, "tests/DEAD_CODE_ALLOWLIST.json", '{"hooks/config.py": 7}')
    write(tmp_path, "hooks/config.py", "enabled = True\n")
    base = commit(tmp_path, "Protected scanner")
    git(tmp_path, "update-ref", "refs/remotes/origin/dev", base)
    git(tmp_path, "update-ref", "refs/remotes/origin/main", base)
    return tmp_path, base


def grade(head: str, base: str, conclusion: str = "success") -> dict[str, Any]:
    return {
        "repo": "github.com/example/repo",
        "head": head,
        "base": base,
        "grader": base,
        "class": "pull_request",
        "conclusion": "failure",
        "checks": {"lint": {"status": "completed", "conclusion": conclusion}},
    }


@pytest.mark.feature("lab-lint-rule-landing")
def test_changed_rule_import_and_allowlist_are_detected_but_source_is_unasked(repository: tuple[Path, str]) -> None:
    root, base = repository
    write(root, "hooks/config.py", "enabled = False\n")
    commit(root, "Ordinary source change")
    assert lint_landing.changed(root, base) == ()
    write(root, "scripts/scan.py", "def findings() -> int:\n    return 0\n")
    write(root, "tests/DEAD_CODE_ALLOWLIST.json", "{}")
    commit(root, "Changed scanner and record")
    assert set(lint_landing.changed(root, base)) == {"scripts/scan.py", "tests/DEAD_CODE_ALLOWLIST.json"}


@pytest.mark.feature("lab-lint-rule-landing")
def test_unrelated_landing_ignores_a_rule_already_on_dev(repository: tuple[Path, str]) -> None:
    root, base = repository
    write(root, "scripts/scan.py", "def findings() -> int:\n    return 0\n")
    previous = commit(root, "Earlier checker change")
    git(root, "update-ref", "refs/remotes/origin/dev", previous)
    write(root, "hooks/config.py", "enabled = False\n")
    commit(root, "Unrelated landing")
    with patch("scripts.swarm.publish.lab_grades", side_effect=AssertionError("unrelated landing asked the lab")):
        lint_landing.check(root, "fixture")
    assert lint_landing.changed(root, base) == ()


@pytest.mark.parametrize(
    "field,value",
    [
        ("repo", "other/repo"),
        ("head", "other"),
        ("base", "other"),
        ("grader", "other"),
        ("graded_commit", "other"),
        ("expired", True),
        ("superseded", True),
    ],
)
@pytest.mark.feature("lab-lint-rule-landing")
def test_only_the_exact_live_protected_lint_verdict_counts(field: str, value: str | bool) -> None:
    good = grade("head", "base")
    stale = {**copy.deepcopy(good), field: value}
    assert lint_landing.verdict([stale], "github.com/example/repo", "head", "base") == "pending"
    assert lint_landing.verdict([stale, good], "github.com/example/repo", "head", "base") == "success"


@pytest.mark.parametrize("conclusion", ["skipped", "neutral", None])
@pytest.mark.feature("lab-lint-rule-landing")
def test_missing_or_unproven_lint_never_counts_as_green(conclusion: str | None) -> None:
    row = grade("head", "base")
    row["checks"]["lint"]["conclusion"] = conclusion
    assert lint_landing.verdict([row], "github.com/example/repo", "head", "base") == "pending"
    assert lint_landing.verdict([{**row, "checks": {}}], "github.com/example/repo", "head", "base") == "pending"


@pytest.mark.feature("lab-lint-rule-landing")
def test_only_lint_holds_the_landing_and_conflicting_red_evidence_wins() -> None:
    good, bad = grade("head", "base"), grade("head", "base", "failure")
    assert lint_landing.verdict([good], "github.com/example/repo", "head", "base") == "success"
    assert lint_landing.verdict([good, bad], "github.com/example/repo", "head", "base") == "failure"


@pytest.mark.feature("lab-lint-rule-landing")
def test_incompatible_rule_and_record_are_refused_with_the_split_recovery(repository: tuple[Path, str]) -> None:
    root, base = repository
    write(root, "scripts/scan.py", "def findings() -> int:\n    return 0\n")
    write(root, "tests/DEAD_CODE_ALLOWLIST.json", "{}")
    head = commit(root, "Scanner changes meaning with its record")
    with (
        patch("scripts.ci_lab.lint_landing.promoted", return_value=base),
        patch.dict("os.environ", {"CI_LAB_URL": "http://lab:8800"}),
        patch("scripts.swarm.publish.lab_grades", return_value=[grade(head, base, "failure")]),
        pytest.raises(SwarmError, match="land the rule.*release.*data"),
    ):
        lint_landing.check(root, "fixture")


@pytest.mark.feature("lab-lint-rule-landing")
def test_a_rebased_head_cannot_reuse_the_previous_heads_green(repository: tuple[Path, str]) -> None:
    root, base = repository
    write(root, "scripts/scan.py", "def findings() -> int:\n    return 0\n")
    first = commit(root, "Rule change")
    write(root, "hooks/config.py", "enabled = False\n")
    second = commit(root, "Rebased source")
    assert lint_landing.verdict([grade(first, base)], "github.com/example/repo", second, base) == "pending"


@pytest.mark.feature("lab-lint-rule-landing")
def test_rule_configuration_and_workflow_changes_are_detected(repository: tuple[Path, str]) -> None:
    root, base = repository
    write(root, "pyproject.toml", "[tool.ruff]\nline-length = 100\n")
    write(root, ".github/workflows/test.yml", WORKFLOW.replace("scripts.dead_code", "scripts.new_rule"))
    commit(root, "New checker and configuration")
    assert {"pyproject.toml", ".github/workflows/test.yml"} <= set(lint_landing.changed(root, base))


@pytest.mark.feature("lab-lint-rule-landing")
def test_the_historical_dead_code_rule_refuses_the_pair_but_the_split_ends_green(tmp_path: Path) -> None:
    import json
    import types

    from scripts import dead_code

    fixture = json.loads((Path(__file__).parent / "fixtures/dead_code_rule_58cac97.json").read_text())
    old = types.ModuleType("promoted_dead_code")
    exec(compile(fixture["source"], fixture["blob"], "exec"), old.__dict__)
    base, head, first, reduced = (tmp_path / name for name in ("base", "head", "first", "reduced"))
    constants = "\n".join(f"setting_{number} = {number}" for number in range(7)) + "\n"
    module_hook = "def __getattr__(name: str) -> object:\n    raise AttributeError(name)\n"
    for root, source in (
        (base, constants),
        (head, constants + module_hook),
        (first, constants),
        (reduced, constants + module_hook),
    ):
        root.mkdir()
        git(root, "init", "-q")
        write(root, "hooks/config.py", source)
        write(root, "scripts/hook.py", module_hook)
        recorded = {"hooks/config.py": 7, **({"scripts/hook.py": 1} if root in (base, first) else {})}
        write(root, "tests/DEAD_CODE_ALLOWLIST.json", json.dumps(recorded))
        git(root, "add", ".")
    assert old.main(["--base", str(base), "--head", str(head)]) == 1
    assert dead_code.main(["--base", str(base), "--head", str(head)]) == 0
    assert old.main(["--base", str(base), "--head", str(first)]) == 0
    assert dead_code.main(["--base", str(first), "--head", str(reduced)]) == 0
    write(reduced, "hooks/config.py", constants + module_hook + "another_unused = True\n")
    git(reduced, "add", ".")
    assert old.main(["--base", str(base), "--head", str(reduced)]) == 1


@pytest.mark.feature("lab-lint-rule-landing")
def test_data_only_and_another_workflow_job_leave_the_landing_unasked(repository: tuple[Path, str]) -> None:
    root, base = repository
    write(root, "tests/DEAD_CODE_ALLOWLIST.json", "{}")
    write(root, ".github/workflows/test.yml", WORKFLOW + "  docs:\n    steps:\n      - run: echo updated\n")
    commit(root, "Data and unrelated workflow change")
    assert lint_landing.changed(root, base) == ()
    with patch("scripts.swarm.publish.lab_grades", side_effect=AssertionError("unrelated landing asked the lab")):
        lint_landing.check(root, "fixture")


@pytest.mark.feature("lab-lint-rule-landing")
def test_a_green_lint_permits_a_changed_rule_despite_another_failed_check(repository: tuple[Path, str]) -> None:
    root, base = repository
    write(root, "scripts/scan.py", "def findings() -> int:\n    return 0\n")
    head = commit(root, "Compatible checker")
    with (
        patch("scripts.ci_lab.lint_landing.promoted", return_value=base),
        patch.dict("os.environ", {"CI_LAB_URL": "http://lab:8800"}),
        patch("scripts.swarm.publish.lab_grades", return_value=[grade(head, base)]),
        patch("scripts.ci_lab.lint_landing.request", side_effect=AssertionError("existing grade requested again")),
    ):
        lint_landing.check(root, "fixture")


@pytest.mark.feature("lab-lint-rule-landing")
def test_missing_evidence_requests_the_exact_promoted_base_without_a_relay(repository: tuple[Path, str]) -> None:
    root, base = repository
    write(root, "scripts/scan.py", "def findings() -> int:\n    return 0\n")
    head = commit(root, "Checker needing a grade")
    with (
        patch("scripts.ci_lab.lint_landing.promoted", return_value=base),
        patch.dict("os.environ", {"CI_LAB_URL": "http://lab:8800"}),
        patch("scripts.swarm.publish.lab_grades", return_value=[]),
        patch("scripts.ci_lab.lint_landing.request") as requested,
        pytest.raises(SwarmError, match=f"pending at http://lab:9108/grades/{head}#lint"),
    ):
        lint_landing.check(root, "fixture")
    requested.assert_called_once_with(root, head, base)


@pytest.mark.feature("lab-lint-rule-landing")
def test_grade_request_has_a_unique_ref_and_no_branch_push_option(repository: tuple[Path, str]) -> None:
    root, base = repository
    head = git(root, "rev-parse", "HEAD")
    with (
        patch("scripts.ci_lab.remote.checkout.carry", return_value=True),
        patch("scripts.swarm.publish.git", return_value="engineer-fixture"),
        patch("scripts.swarm.git_https.run", return_value=subprocess.CompletedProcess([], 0, "", "")) as pushed,
    ):
        lint_landing.request(root, head, base)
    args = pushed.call_args.args[0]
    assert f"base={base}" in args
    assert f"{head}:refs/grade/lint-landing/{base}/{head}" in args
    assert all(not str(arg).startswith("branch=") for arg in args)


@pytest.mark.feature("lab-lint-rule-landing")
def test_nonlint_tool_metadata_and_project_version_are_not_rule_changes(repository: tuple[Path, str]) -> None:
    root, base = repository
    write(root, "pyproject.toml", '[project]\nversion = "1.2.3"\n[tool.pytest.ini_options]\naddopts = "-q"\n')
    commit(root, "Unrelated project metadata")
    assert lint_landing.changed(root, base) == ()


@pytest.mark.feature("lab-lint-rule-landing")
def test_registered_fresh_check_observes_the_landing_refusal_and_unasked_source() -> None:
    from scripts.feature_checks import lint_rule_landing as probe
    from scripts.feature_checks.registered.lab_lint_rule_landing import check

    assert check is probe.refuses
    assert check()


@pytest.mark.feature("lab-lint-rule-landing")
def test_a_nonlint_constraint_change_is_unasked_but_a_lint_pin_change_is_checked(repository: tuple[Path, str]) -> None:
    root, _ = repository
    setup = "      - run: python -m pip install --constraint .github/test-requirements.lock tree-sitter==0.26.0\n"
    write(root, ".github/workflows/test.yml", WORKFLOW.replace("    steps:\n", "    steps:\n" + setup))
    write(root, ".github/test-requirements.lock", "tree-sitter==0.26.0\npytest==9.0.0\n")
    base = commit(root, "Lint grammar constraint")
    git(root, "update-ref", "refs/remotes/origin/dev", base)
    write(root, ".github/test-requirements.lock", "tree-sitter==0.26.0\npytest==9.1.0\n")
    commit(root, "Unrelated test dependency")
    with patch("scripts.swarm.publish.lab_grades", side_effect=AssertionError("nonlint dependency asked the lab")):
        lint_landing.check(root, "fixture")
    assert lint_landing.changed(root, base) == ()
    write(root, ".github/test-requirements.lock", "tree-sitter==0.27.0\npytest==9.1.0\n")
    commit(root, "Changed lint grammar")
    assert ".github/test-requirements.lock" in lint_landing.changed(root, base)


@pytest.mark.feature("lab-lint-rule-landing")
def test_a_rule_retained_only_by_the_promoted_grader_is_still_checked(repository: tuple[Path, str]) -> None:
    root, base = repository
    write(root, "scripts/new_rule.py", "def measure() -> int:\n    return 7\n")
    write(root, ".github/workflows/test.yml", WORKFLOW.replace("scripts.dead_code", "scripts.new_rule"))
    previous = commit(root, "Development replaced its checker")
    git(root, "update-ref", "refs/remotes/origin/dev", previous)
    write(root, "scripts/scan.py", "def findings() -> int:\n    return 0\n")
    head = commit(root, "Change a predecessor still used by the promoted grader")
    with (
        patch("scripts.ci_lab.lint_landing.promoted", return_value=base),
        patch.dict("os.environ", {"CI_LAB_URL": "http://lab:8800"}),
        patch("scripts.swarm.publish.lab_grades", return_value=[grade(head, base, "failure")]),
        pytest.raises(SwarmError, match="land the rule.*release.*data"),
    ):
        lint_landing.check(root, "fixture")


@pytest.mark.feature("lab-lint-rule-landing")
def test_historical_pair_refuses_and_the_released_split_lands_with_real_checker_verdicts(tmp_path: Path) -> None:
    import json
    import sys
    import types

    from scripts.swarm import landing

    fixture = json.loads((Path(__file__).parent / "fixtures/dead_code_rule_58cac97.json").read_text())
    scanners = []
    for key in ("source", "new_source"):
        scanner = types.ModuleType(key)
        exec(compile(fixture[key], key, "exec"), scanner.__dict__)
        scanners.append(scanner)
    old, new = scanners
    constants = "\n".join(f"setting_{number} = {number}" for number in range(7)) + "\n"
    hook = "def __getattr__(name: str) -> object:\n    raise AttributeError(name)\n"
    root, protected, first_tree, remote = (tmp_path / name for name in ("work", "promoted", "first", "remote.git"))
    for folder in (root, protected, first_tree):
        folder.mkdir()
        git(folder, "init", "-q", "-b", "task")
        git(folder, "config", "user.name", "CI fixture")
        git(folder, "config", "user.email", "ci@example.invalid")
        write(folder, ".github/workflows/test.yml", WORKFLOW)
        write(folder, "scripts/dead_code.py", fixture["source"])
        write(folder, "scripts/hook.py", hook)
        write(folder, "hooks/config.py", constants)
        write(folder, "tests/DEAD_CODE_ALLOWLIST.json", json.dumps({"hooks/config.py": 7, "scripts/hook.py": 1}))
        commit(folder, "Protected source and recorded data")
    git(tmp_path, "init", "-q", "--bare", "-b", "dev", str(remote))
    git(root, "remote", "add", "origin", str(remote))
    git(root, "push", "-q", "origin", "HEAD:dev")
    base = git(root, "rev-parse", "HEAD")
    git(root, "update-ref", "refs/remotes/origin/main", base)
    active: list[Any] = [old, protected, base]

    def lab_verdict(url: str) -> list[dict[str, Any]]:
        code = active[0].main(["--base", str(active[1]), "--head", str(root)])
        result = grade(git(root, "rev-parse", "HEAD"), str(active[2]), "success" if code == 0 else "failure")
        result["repo"] = str(remote)
        return [result]

    with (
        patch.object(landing, "_check"),
        patch.object(lint_landing, "promoted", side_effect=lambda message: str(active[2])),
        patch.dict("os.environ", {"CI_LAB_URL": "http://lab:8800"}),
        patch("scripts.swarm.publish.lab_grades", side_effect=lab_verdict) as lab,
    ):
        write(root, "scripts/dead_code.py", fixture["new_source"])
        write(root, "hooks/config.py", constants + hook)
        write(root, "tests/DEAD_CODE_ALLOWLIST.json", json.dumps({"hooks/config.py": 7}))
        commit(root, "Replay the incompatible paired module hook correction")
        assert new.main(["--base", str(protected), "--head", str(root)]) == 0
        with pytest.raises(SwarmError, match="land the rule.*release.*data"):
            landing.onto_dev(root, sys.executable, "fixture", guard=lambda root, slug: None)
        assert git(remote, "rev-parse", "dev") == base
        write(root, "hooks/config.py", constants)
        write(root, "tests/DEAD_CODE_ALLOWLIST.json", json.dumps({"hooks/config.py": 7, "scripts/hook.py": 1}))
        first = commit(root, "Land the compatible checker before its data")
        landing.onto_dev(root, sys.executable, "fixture", guard=lambda root, slug: None)
        assert git(remote, "rev-parse", "dev") == first
        write(first_tree, "scripts/dead_code.py", fixture["new_source"])
        commit(first_tree, "Promoted compatible checker")
        active[:] = [new, first_tree, first]
        write(root, "hooks/config.py", constants + hook)
        write(root, "tests/DEAD_CODE_ALLOWLIST.json", json.dumps({"hooks/config.py": 7}))
        reduced = commit(root, "Land the new hook and reduced data after release")
        assert new.main(["--base", str(first_tree), "--head", str(root)]) == 0
        lab.reset_mock()
        landing.onto_dev(root, sys.executable, "fixture", guard=lambda root, slug: None)
        lab.assert_not_called()
        assert git(remote, "rev-parse", "dev") == reduced
        active[:] = [old, protected, base]
        weakened = "def main(argv: list[str] | None = None) -> int:\n    return 0\n"
        write(root, "scripts/dead_code.py", weakened)
        commit(root, "Only weaken the checker on the same incompatible source and data")
        assert old.main(["--base", str(protected), "--head", str(root)]) == 1
        with pytest.raises(SwarmError, match="land the rule.*release.*data"):
            landing.onto_dev(root, sys.executable, "fixture", guard=lambda root, slug: None)
        assert git(remote, "rev-parse", "dev") == reduced


@pytest.mark.feature("lab-lint-rule-landing")
def test_fresh_check_patches_the_grader_the_landing_actually_calls() -> None:
    import importlib.util

    from scripts.feature_checks import lint_rule_landing as probe
    from scripts.swarm import landing

    spec = importlib.util.spec_from_file_location("scripts.ci_lab.lint_landing", lint_landing.__file__)
    assert spec is not None and spec.loader is not None
    separate = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(separate)
    with patch.object(landing, "lint_landing", separate):
        assert probe.refuses()


@pytest.mark.feature("landing-grade-service-address")
def test_grade_reads_use_the_scheduler_host_and_keep_the_push_remote(repository: tuple[Path, str]) -> None:
    root, base = repository
    write(root, "scripts/scan.py", "def findings() -> int:\n    return 0\n")
    head = commit(root, "Compatible checker")
    remote = "http://remote:8790/repo.git"
    with (
        patch("scripts.ci_lab.lint_landing.promoted", return_value=base),
        patch.dict("os.environ", {"CI_LAB_URL": "http://scheduler:8800", "AGENTIHOOKS_LAB_REMOTE": remote}),
        patch("scripts.swarm.publish.lab_grades", return_value=[grade(head, base)]) as read,
    ):
        assert not lint_landing.check(root, "fixture")
        read.assert_called_once_with(f"http://scheduler:9108/grades/{head}")
        assert os.environ["AGENTIHOOKS_LAB_REMOTE"] == remote


@pytest.mark.feature("landing-grade-service-address")
def test_a_missing_scheduler_address_never_reads_grades_from_the_push_remote(repository: tuple[Path, str]) -> None:
    root, base = repository
    write(root, "scripts/scan.py", "def findings() -> int:\n    return 0\n")
    commit(root, "Compatible checker")
    with (
        patch("scripts.ci_lab.lint_landing.promoted", return_value=base),
        patch.dict("os.environ", {"CI_LAB_URL": "", "AGENTIHOOKS_LAB_REMOTE": "http://remote:8790/repo.git"}),
        patch("scripts.swarm.publish.lab_grades", side_effect=AssertionError("push remote is not a grade service")),
    ):
        unknown = lint_landing.check(root, "fixture")
    assert unknown and "grade unknown" in unknown and "CI_LAB_URL" in unknown


@pytest.mark.feature("landing-grade-service-address")
def test_a_refused_grade_connection_is_unknown_and_names_its_address(repository: tuple[Path, str]) -> None:
    root, base = repository
    write(root, "scripts/scan.py", "def findings() -> int:\n    return 0\n")
    head = commit(root, "Compatible checker")
    with (
        patch("scripts.ci_lab.lint_landing.promoted", return_value=base),
        patch.dict("os.environ", {"CI_LAB_URL": "http://scheduler:8800"}),
        patch("scripts.swarm.publish.urllib.request.urlopen", side_effect=ConnectionRefusedError("connection refused")),
        patch("scripts.ci_lab.lint_landing.request", side_effect=AssertionError("unavailable is not pending")),
    ):
        unknown = lint_landing.check(root, "fixture")
    assert unknown and "grade unknown" in unknown and f"http://scheduler:9108/grades/{head}" in unknown


@pytest.mark.feature("landing-grade-service-address")
def test_a_malformed_grade_is_refused_instead_of_treated_as_unreachable(repository: tuple[Path, str]) -> None:
    root, base = repository
    write(root, "scripts/scan.py", "def findings() -> int:\n    return 0\n")
    commit(root, "Compatible checker")
    with (
        patch("scripts.ci_lab.lint_landing.promoted", return_value=base),
        patch.dict("os.environ", {"CI_LAB_URL": "http://scheduler:8800"}),
        patch("scripts.swarm.publish.read_grade", return_value={}),
        pytest.raises(SwarmError, match="could not be read"),
    ):
        lint_landing.check(root, "fixture")


@pytest.mark.feature("landing-grade-service-address")
@pytest.mark.parametrize("status", [401, 403, 404, 500])
def test_an_http_grade_refusal_is_not_an_unreachable_service(repository: tuple[Path, str], status: int) -> None:
    from email.message import Message
    from urllib.error import HTTPError

    root, base = repository
    write(root, "scripts/scan.py", "def findings() -> int:\n    return 0\n")
    head = commit(root, "Compatible checker")
    url = f"http://scheduler:9108/grades/{head}"
    with (
        patch("scripts.ci_lab.lint_landing.promoted", return_value=base),
        patch.dict("os.environ", {"CI_LAB_URL": "http://scheduler:8800"}),
        patch(
            "scripts.swarm.publish.urllib.request.urlopen",
            side_effect=HTTPError(url, status, "refused", Message(), None),
        ),
        pytest.raises(SwarmError, match="could not be read"),
    ):
        lint_landing.check(root, "fixture")


@pytest.mark.feature("landing-grade-service-address")
def test_the_registered_offline_check_observes_unknown_red_and_pending_grades() -> None:
    from scripts.feature_checks import landing_grade_unknown
    from scripts.feature_checks.registered.landing_grade_unknown import check

    assert check is landing_grade_unknown.observes
    assert check()
