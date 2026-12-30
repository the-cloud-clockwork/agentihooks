import json
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from scripts import ci_changelog_fragments, ci_prepush
from scripts.ci_prepush import gate_lint
from scripts.swarm import merge_queue, publish_queue
from scripts.swarm.store import SwarmError


def _git(root, *args):
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, check=True).stdout.strip()


def _commit(root, files, message):
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    _git(root, "add", *files)
    _git(root, "commit", "-q", "-m", message)


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("AGENTIHOOKS_ALLOW_LOCAL_TEST_RUN", "true")
    root = tmp_path / "repo"
    root.mkdir()
    _git(root, "init", "-q", "-b", "dev")
    _git(root, "config", "user.email", "t@example.com")
    _git(root, "config", "user.name", "t")
    _commit(
        root,
        {
            "hooks/guard.py": "K = 1\n",
            "scripts/alpha.py": "A = 1\n",
            "scripts/beta.py": "B = 1\n",
            "scripts/size_limits.py": "GRADER = 1\n",
            "tests/test_alpha.py": "from scripts.alpha import A\n",
            "tests/test_beta.py": "from scripts.beta import B\n",
            "tests/sub/helpers.py": "H = 1\n",
            "tests/sub/test_gamma.py": "G = 1\n",
            "tests/sub/test_delta.py": "D = 1\n",
            "tests/sub/deep/test_epsilon.py": "E = 1\n",
            "tests/helpers.py": "R = 1\n",
            "tests/SIZE_ALLOWLIST.json": '{"base": {}}\n',
        },
        "base",
    )
    _git(root, "branch", "base")
    return root


class _Runner:
    def __init__(self, failing=()):
        self.failing, self.calls = set(failing), []

    def __call__(self, command, cwd, env):
        self.calls.append((command, cwd, env))
        return subprocess.CompletedProcess(command, 1 if command[2] in self.failing else 0)


@pytest.mark.feature("ci-prepush-frozen-gate-warning")
def test_prepush_warns_of_frozen_gate_content_that_main_does_not_accept(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    frozen, registry = ".github/workflows/writer-lock.yml", "tests/registry/FROZEN_GATES.json"
    _commit(repo, {frozen: "name: kept\n"}, "frozen")
    accepted = _git(repo, "rev-parse", f"HEAD:{frozen}")
    _commit(repo, {registry: json.dumps({frozen: [accepted]})}, "registry")
    _git(repo, "update-ref", "refs/remotes/origin/main", "HEAD")
    _git(repo, "branch", "-f", "base")
    warning = f"::warning::The head changes the frozen gate file {frozen} to content"

    _commit(repo, {frozen: "name: changed\n"}, "change")
    assert ci_prepush.run(repo, "base", execute=_Runner()) == 0
    assert warning in capsys.readouterr().out

    _commit(repo, {frozen: "name: kept\n"}, "put back")
    assert ci_prepush.run(repo, "base", execute=_Runner()) == 0
    assert warning not in capsys.readouterr().out


class _SleepingRunner:
    def __init__(self, seconds: list[float]) -> None:
        self.seconds, self.calls = seconds, 0

    def __call__(self, command: list[str], cwd: Path, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
        time.sleep(self.seconds[self.calls])
        self.calls += 1
        return subprocess.CompletedProcess(command, 0)


_TIMED = re.compile(r"ci_prepush: (.+) took (\d+\.\d\d)s")


def _untimed(text: str) -> str:
    return "".join(line for line in text.splitlines(keepends=True) if not _TIMED.fullmatch(line.rstrip("\n")))


def test_tests_for_selects_changed_tests_and_importers_grouped_by_directory(repo):
    _commit(repo, {"tests/sub/test_gamma.py": "G = 2\n", "scripts/alpha.py": "A = 2\n", "README.md": "x\n"}, "change")

    assert ci_prepush.tests_for(repo, ci_prepush.changed(repo, "base")) == [
        "tests/test_alpha.py",
        "tests/sub/test_gamma.py",
    ]


def test_a_changed_test_helper_selects_the_tests_beside_and_below_it(repo):
    _commit(repo, {"tests/sub/helpers.py": "H = 2\n"}, "helper")

    assert ci_prepush.tests_for(repo, ci_prepush.changed(repo, "base")) == [
        "tests/sub/test_delta.py",
        "tests/sub/test_gamma.py",
        "tests/sub/deep/test_epsilon.py",
    ]


LOGIN_TEST = "tests/test_login.py"
QUOTED = 'import pytest\n\n\n@pytest.mark.feature("login")\ndef test_login():\n    assert True\n'
LOGIN_MAP = (
    '{"features": [{"id": "login", "origin": "inventory", "behaviour": "Login works.", "seam": "login",'
    ' "tests": ["tests/test_login.py::test_login"]}]}\n'
)


@pytest.fixture
def mapped(repo: Path) -> Path:
    scripts = Path(ci_prepush.__file__).resolve().parents[1]
    _commit(
        repo,
        {
            "scripts/__init__.py": "",
            "scripts/feature_map.py": (scripts / "feature_map.py").read_text(),
            "scripts/locked_tests.py": (scripts / "locked_tests.py").read_text(),
            "feature-map.json": LOGIN_MAP,
            LOGIN_TEST: QUOTED,
        },
        "map",
    )
    _git(repo, "branch", "-f", "base")
    return repo


def _feature_step(root: Path, grade: Path) -> list[str]:
    return dict(ci_prepush.plan(root, "base", grade))["feature markers"]


@pytest.mark.feature("prepush-feature-markers")
def test_the_feature_marker_step_refuses_a_changed_test_whose_marker_names_a_constant(
    mapped: Path, tmp_path: Path
) -> None:
    constant = 'import pytest\n\nLOGIN = "login"\n\n\n@pytest.mark.feature(LOGIN)\ndef test_login():\n    assert True\n'
    _commit(mapped, {LOGIN_TEST: constant, "tests/helpers.py": "R = 2\n"}, "constant")

    step = _feature_step(mapped, tmp_path / "grade")
    result = subprocess.run(step, cwd=mapped, capture_output=True, text=True, check=False)

    assert step == [sys.executable, "-m", "scripts.feature_map", "--root", str(mapped), "--files", LOGIN_TEST]
    assert result.returncode == 1
    assert result.stderr.endswith(f"ValueError: {LOGIN_TEST}::test_login: feature marker requires an id\n")


@pytest.mark.feature("prepush-feature-markers")
def test_the_feature_marker_step_passes_a_changed_test_with_a_quoted_known_id(mapped: Path, tmp_path: Path) -> None:
    _commit(mapped, {LOGIN_TEST: QUOTED + "\n\ndef test_plain():\n    assert True\n"}, "quoted")

    step = _feature_step(mapped, tmp_path / "grade")
    result = subprocess.run(step, cwd=mapped, capture_output=True, text=True, check=False)

    assert result.returncode == 0, result.stderr
    assert result.stdout == "Feature markers: 2 tests in 1 test files match the feature map\n"


@pytest.mark.feature("prepush-feature-markers")
def test_the_feature_marker_step_runs_only_when_a_test_file_changed(mapped: Path, tmp_path: Path) -> None:
    grade = tmp_path / "grade"
    assert "feature markers" not in dict(ci_prepush.plan(mapped, "base", grade))
    unchanged = {"scripts/beta.py": "B = 2\n", "tests/helpers.py": "R = 2\n", "scripts/test_tool.py": "T = 1\n"}
    _commit(mapped, {**unchanged, "tests/test_data.json": "{}\n"}, "no test file")
    assert "feature markers" not in dict(ci_prepush.plan(mapped, "base", grade))

    _commit(mapped, {"tests/sub/test_gamma.py": "G = 2\n", "tests/sub/login_test.py": "L = 1\n"}, "tests")

    assert _feature_step(mapped, grade)[-3:] == ["--files", "tests/sub/login_test.py", "tests/sub/test_gamma.py"]


@pytest.mark.feature("prepush-feature-markers")
@pytest.mark.parametrize("move", [["rm", "-q", LOGIN_TEST], ["mv", LOGIN_TEST, "tests/test_signin.py"]])
def test_the_feature_marker_step_refuses_a_deleted_or_renamed_test_file_an_entry_lists(
    mapped: Path, tmp_path: Path, move: list[str]
) -> None:
    _git(mapped, *move)
    _git(mapped, "commit", "-q", "-m", "move")

    step = _feature_step(mapped, tmp_path / "grade")
    result = subprocess.run(step, cwd=mapped, capture_output=True, text=True, check=False)

    assert LOGIN_TEST in step
    assert result.returncode == 1
    assert result.stderr.endswith(f"ValueError: login: missing behaviour test {LOGIN_TEST}::test_login\n")


@pytest.mark.feature("prepush-feature-markers")
@pytest.mark.parametrize("held", ["feature-map.json", "scripts/feature_map.py"])
def test_plan_adds_no_feature_marker_step_without_both_the_map_and_its_validator(
    repo: Path, tmp_path: Path, held: str
) -> None:
    _commit(repo, {held: "{}\n", "tests/test_beta.py": "B = 3\n"}, "half")

    assert "feature markers" not in dict(ci_prepush.plan(repo, "base", tmp_path / "grade"))


@pytest.mark.feature("prepush-rule-ownership")
@pytest.mark.parametrize("owned", [False, True])
def test_rule_only_push_checks_feature_rule_ownership(mapped: Path, tmp_path: Path, owned: bool) -> None:
    if owned:
        _commit(
            mapped,
            {
                "feature-map.json": LOGIN_MAP.replace(
                    '"seam": "login"', '"seam": "login", "semgrep_rule": "feature-login"'
                )
            },
            "owner",
        )
        _git(mapped, "branch", "-f", "base")
    _commit(mapped, {".semgrep/features/nested/login.yaml": "rules:\n  - id: feature-login\n"}, "rule only")
    command = dict(ci_prepush.plan(mapped, "base", tmp_path / "grade"))["feature rule ownership"]
    result = subprocess.run(command, cwd=mapped, capture_output=True, text=True, check=False)
    assert result.returncode == (0 if owned else 1), result.stderr
    if owned:
        assert result.stdout == "Feature rule ownership: 1 rules covered\n"
    else:
        assert "unmapped rule: ['feature-login']" in result.stderr

    def execute(command: list[str], cwd: Path, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
        if "--rule-ownership" in command:
            return subprocess.run(command, cwd=cwd, env=env, capture_output=True, text=True, check=False)
        return subprocess.CompletedProcess(command, 0)

    assert ci_prepush.run(mapped, "base", execute) == (0 if owned else 1)
    assert ci_prepush.passed(mapped) is owned


@pytest.mark.feature("prepush-rule-ownership")
@pytest.mark.parametrize("name", ["feature-map.json", "feature-map.d/owner.json", ".semgrep/features/login.yml"])
def test_ownership_stage_runs_for_each_metadata_change(mapped: Path, tmp_path: Path, name: str) -> None:
    content = LOGIN_MAP + " " if name == "feature-map.json" else "{}\n"
    _commit(mapped, {name: content}, "metadata")
    command = dict(ci_prepush.plan(mapped, "base", tmp_path / "grade"))["feature rule ownership"]
    assert command == [sys.executable, "-m", "scripts.feature_map", "--root", str(mapped), "--rule-ownership"]


@pytest.mark.feature("prepush-rule-ownership")
def test_ownership_stage_skips_unrelated_changes(mapped: Path, tmp_path: Path) -> None:
    _commit(mapped, {"scripts/beta.py": "B = 2\n", ".semgrep-incidents/incident.yml": "rules: []\n"}, "unrelated")
    assert "feature rule ownership" not in dict(ci_prepush.plan(mapped, "base", tmp_path / "grade"))


@pytest.mark.feature("prepush-rule-ownership")
@pytest.mark.parametrize("missing", ["feature-map.json", "scripts/feature_map.py"])
def test_ownership_stage_requires_map_and_validator(mapped: Path, tmp_path: Path, missing: str) -> None:
    (mapped / missing).unlink()
    _commit(mapped, {".semgrep/features/login.yml": "rules:\n  - id: feature-login\n"}, "missing prerequisite")
    assert "feature rule ownership" not in dict(ci_prepush.plan(mapped, "base", tmp_path / "grade"))


def test_a_root_test_helper_selects_only_the_root_tests(repo):
    _commit(repo, {"tests/helpers.py": "R = 2\n"}, "root helper")

    assert ci_prepush.tests_for(repo, ci_prepush.changed(repo, "base")) == [
        "tests/test_alpha.py",
        "tests/test_beta.py",
    ]


def test_a_test_named_file_outside_tests_is_not_run_itself(repo):
    _commit(repo, {"scripts/test_tool.py": "T = 1\n"}, "tool")

    assert ci_prepush.tests_for(repo, ci_prepush.changed(repo, "base")) == []


def test_tests_for_skips_deleted_files(repo):
    _git(repo, "rm", "-q", "tests/test_beta.py")
    _git(repo, "commit", "-q", "-m", "drop")

    assert ci_prepush.changed(repo, "base") == []


def test_an_unknown_base_fails_loudly(repo):
    with pytest.raises(subprocess.CalledProcessError):
        ci_prepush.changed(repo, "no-such-base")


@pytest.mark.feature("prepush-lint-held-folders")
def test_plan_grades_size_with_the_base_grader_and_runs_two_workers(repo, tmp_path):
    _commit(repo, {"scripts/beta.py": "B = 2\n", "scripts/size_limits.py": "GRADER = 2\n"}, "change")
    grade = tmp_path / "grade"
    (grade / "tests").mkdir(parents=True)

    steps = dict(ci_prepush.plan(repo, "base", grade))

    assert steps == {
        "ruff check": [sys.executable, "-m", "ruff", "check", "hooks/", "scripts/", "tests/"],
        "ruff format": [sys.executable, "-m", "ruff", "format", "--check", "hooks/", "scripts/", "tests/"],
        "size limits": [
            sys.executable,
            "-I",
            str(grade / "scripts/size_limits.py"),
            "--base",
            str(grade),
            "--head",
            str(repo),
        ],
        "tests": [sys.executable, "-m", "pytest", "-n", "2", "--dist", "loadgroup", "-q", "tests/test_beta.py"],
    }
    assert (grade / "tests/SIZE_ALLOWLIST.json").read_text() == '{"base": {}}\n'
    assert (grade / "scripts/size_limits.py").read_text() == "GRADER = 1\n"


@pytest.mark.feature("prepush-size-step-needs-base-allowlist")
def test_plan_reads_the_allowlist_and_grader_at_the_merge_base(repo, tmp_path):
    _git(repo, "checkout", "-q", "-b", "work")
    _commit(repo, {"scripts/beta.py": "B = 2\n"}, "change")
    _git(repo, "checkout", "-q", "base")
    _commit(
        repo, {"tests/SIZE_ALLOWLIST.json": '{"shrunk": {}}\n', "scripts/size_limits.py": "GRADER = 3\n"}, "base moves"
    )
    _git(repo, "checkout", "-q", "work")
    grade = tmp_path / "grade"

    ci_prepush.plan(repo, "base", grade)

    assert (grade / "tests/SIZE_ALLOWLIST.json").read_text() == '{"base": {}}\n'
    assert (grade / "scripts/size_limits.py").read_text() == "GRADER = 1\n"


def test_plan_snapshots_the_base_sources_the_allowlist_names(repo, tmp_path):
    allowlist = (
        '{"scripts/old.py::planted": {"PLR0913": 8}, "scripts/long.py": {"file-lines": 9}, "gone.py::x": {},'
        ' "deep/er/odd::old.py::planted": {"PLR0913": 8}}\n'
    )
    _commit(
        repo,
        {
            "tests/SIZE_ALLOWLIST.json": allowlist,
            "scripts/old.py": "def planted(): ...\n",
            "scripts/long.py": "L = 1\n",
            "deep/er/odd::old.py": "def planted(): ...\n",
        },
        "allowlisted",
    )
    _git(repo, "branch", "-f", "base")
    _git(repo, "checkout", "-q", "-b", "work")
    _commit(repo, {"scripts/old.py": "MOVED = 1\n"}, "move")
    grade = tmp_path / "grade"

    ci_prepush.plan(repo, "base", grade)

    assert (grade / "scripts/old.py").read_text() == "def planted(): ...\n"
    assert (grade / "scripts/long.py").read_text() == "L = 1\n"
    assert (grade / "deep/er/odd::old.py").read_text() == "def planted(): ...\n"
    assert not (grade / "deep/er/odd").exists()
    assert not (grade / "gone.py").exists()
    assert not (grade / "scripts/beta.py").exists()


@pytest.mark.parametrize("value", [None, "false", "0", "yes"])
def test_plan_skips_local_tests_unless_true(repo, tmp_path, monkeypatch, value):
    _commit(repo, {"scripts/beta.py": "B = 2\n"}, "change")
    if value is None:
        monkeypatch.delenv("AGENTIHOOKS_ALLOW_LOCAL_TEST_RUN")
    else:
        monkeypatch.setenv("AGENTIHOOKS_ALLOW_LOCAL_TEST_RUN", value)
    assert [name for name, _ in ci_prepush.plan(repo, "base", tmp_path / "grade")] == [
        "ruff check",
        "ruff format",
        "size limits",
    ]


def test_plan_skips_tests_when_the_change_touches_none(repo, tmp_path):
    _commit(repo, {"README.md": "x\n"}, "docs")

    assert [name for name, _ in ci_prepush.plan(repo, "base", tmp_path / "grade")] == [
        "ruff check",
        "ruff format",
        "size limits",
    ]


@pytest.mark.feature("prepush-lint-held-folders")
def test_plan_leaves_out_ruff_where_the_repository_holds_no_linted_folder(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _git(repo, "rm", "-r", "-q", "hooks", "scripts", "tests")
    _git(repo, "commit", "-q", "-m", "no linted folders")

    assert [name for name, _ in ci_prepush.plan(repo, "base", tmp_path / "grade")] == ["size limits"]
    assert capsys.readouterr().out == (
        "ci_prepush: ruff check and ruff format skipped; the repository holds none of hooks/, scripts/, tests/ "
        "to lint.\n"
    )


def _type_command(repo: Path, grader: Path, snapshot: Path) -> list[str]:
    return [
        sys.executable,
        "-m",
        "scripts.type_env",
        "--grader",
        str(grader),
        "--root",
        str(repo),
        "--direct-importers",
        "--base",
        str(snapshot),
        "--head",
        str(repo),
    ]


def test_plan_grades_types_with_the_base_tip_gate_against_the_merge_base(repo: Path, tmp_path: Path) -> None:
    _commit(repo, {"scripts/type_gate.py": "GATE = 1\n"}, "gate")
    _git(repo, "branch", "-f", "base")
    _git(repo, "checkout", "-q", "-b", "work")
    _commit(repo, {"scripts/type_gate.py": "GATE = 2\n", "scripts/beta.py": "B = 2\n"}, "change")
    _git(repo, "checkout", "-q", "base")
    _commit(repo, {"scripts/type_gate.py": "GATE = 3\n", "scripts/alpha.py": "A = 3\n"}, "base moves")
    _git(repo, "checkout", "-q", "work")
    grade = tmp_path / "grade"
    grade.mkdir()

    steps = dict(ci_prepush.plan(repo, "base", grade))

    snapshot = grade / "types-base"
    grader = grade / "type_gate.py"
    assert steps["strict types"] == _type_command(repo, grader, snapshot)
    assert grader.read_text() == "GATE = 3\n"
    assert (snapshot / "scripts/type_gate.py").read_text() == "GATE = 1\n"
    assert (snapshot / "scripts/alpha.py").read_text() == "A = 1\n"
    assert (snapshot / "scripts/beta.py").read_text() == "B = 1\n"


def test_plan_grades_types_with_the_head_gate_when_the_base_has_none(repo: Path, tmp_path: Path) -> None:
    _commit(repo, {"scripts/type_gate.py": "GATE = 2\n"}, "introduce the gate")
    grade = tmp_path / "grade"
    grade.mkdir()

    steps = dict(ci_prepush.plan(repo, "base", grade))

    assert steps["strict types"] == _type_command(repo, repo / "scripts/type_gate.py", grade / "types-base")


@pytest.mark.parametrize("value", [None, "false", "true"])
def test_plan_grades_types_only_where_local_test_runs_are_allowed(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, value: str | None
) -> None:
    _commit(repo, {"scripts/type_gate.py": "GATE = 2\n"}, "introduce the gate")
    if value is None:
        monkeypatch.delenv("AGENTIHOOKS_ALLOW_LOCAL_TEST_RUN")
    else:
        monkeypatch.setenv("AGENTIHOOKS_ALLOW_LOCAL_TEST_RUN", value)

    names = [name for name, _ in ci_prepush.plan(repo, "base", tmp_path / "grade")]

    assert ("strict types" in names) is (value == "true")


def test_run_stamps_head_when_every_step_passes(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _commit(repo, {"scripts/alpha.py": "A = 3\n"}, "change")
    (repo / "notes.txt").write_text("untracked\n")
    monkeypatch.setenv("AGENTIHOOKS_SWARM_REDIS_URL", "redis://x")
    monkeypatch.setenv("REDIS_PASSWORD", "x")
    runner = _Runner()

    assert ci_prepush.run(repo, "base", runner) == 0

    assert ci_prepush.passed(repo)
    head = _git(repo, "rev-parse", "HEAD")
    assert _untimed(capsys.readouterr().out) == (
        "ci_prepush: ruff check\nci_prepush: ruff format\nci_prepush: size limits\nci_prepush: tests\n"
        f"ci_prepush: every cheap gate passed on {head[:12]}; push it.\n"
    )
    assert len(runner.calls) == 4
    for _, cwd, env in runner.calls:
        assert cwd == repo
        assert not [name for name in env if "REDIS" in name]
        assert env["PATH"]


@pytest.mark.feature("prepush-stage-times")
def test_run_prints_each_stage_time_and_the_total(repo: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _commit(repo, {"scripts/alpha.py": "A = 3\n"}, "change")
    stages, sleeps = ["ruff check", "ruff format", "size limits", "tests"], [0.05, 0.4, 0.05, 0.05]

    assert ci_prepush.run(repo, "base", _SleepingRunner(sleeps)) == 0

    head = _git(repo, "rev-parse", "HEAD")
    lines = capsys.readouterr().out.splitlines()
    timed = [(found[1], float(found[2])) for line in lines if (found := _TIMED.fullmatch(line))]
    took = dict(timed)
    assert [name for name, _ in timed] == [*stages, "the gate"]
    for name, sleep in zip(stages, sleeps, strict=True):
        assert lines[lines.index(f"ci_prepush: {name}") + 1] == f"ci_prepush: {name} took {took[name]:.2f}s"
        assert took[name] >= sleep
    assert max(stages, key=took.__getitem__) == "ruff format"
    assert took["the gate"] >= sum(sleeps)
    assert lines[-2:] == [
        f"ci_prepush: the gate took {took['the gate']:.2f}s",
        f"ci_prepush: every cheap gate passed on {head[:12]}; push it.",
    ]


@pytest.mark.feature("prepush-size-step-needs-base-allowlist")
def test_run_leaves_out_the_size_step_where_the_base_holds_no_allowlist(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _git(repo, "rm", "-q", "tests/SIZE_ALLOWLIST.json", "scripts/size_limits.py")
    _git(repo, "commit", "-q", "-m", "no size gate")
    _git(repo, "branch", "-f", "base")
    _commit(repo, {"scripts/alpha.py": "A = 3\n"}, "change")
    runner = _Runner()

    assert ci_prepush.run(repo, "base", runner) == 0

    assert ci_prepush.passed(repo)
    merge_base, head = _git(repo, "rev-parse", "base"), _git(repo, "rev-parse", "HEAD")
    assert _untimed(capsys.readouterr().out) == (
        f"ci_prepush: size limits skipped; the merge base {merge_base[:12]} holds no tests/SIZE_ALLOWLIST.json "
        "to grade against.\n"
        "ci_prepush: ruff check\nci_prepush: ruff format\nci_prepush: tests\n"
        f"ci_prepush: every cheap gate passed on {head[:12]}; push it.\n"
    )
    assert [command[2] for command, _, _ in runner.calls] == ["ruff", "ruff", "pytest"]


@pytest.mark.feature("prepush-size-step-needs-base-allowlist")
def test_run_leaves_out_the_size_step_where_the_base_holds_the_allowlist_but_no_grader(
    repo: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _git(repo, "rm", "-q", "scripts/size_limits.py")
    _git(repo, "commit", "-q", "-m", "no size grader")
    _git(repo, "branch", "-f", "base")
    _commit(repo, {"scripts/alpha.py": "A = 3\n"}, "change")
    runner = _Runner()

    assert ci_prepush.run(repo, "base", runner) == 0

    assert ci_prepush.passed(repo)
    merge_base, head = _git(repo, "rev-parse", "base"), _git(repo, "rev-parse", "HEAD")
    assert _untimed(capsys.readouterr().out) == (
        f"ci_prepush: size limits skipped; the merge base {merge_base[:12]} holds no scripts/size_limits.py "
        "to grade against.\n"
        "ci_prepush: ruff check\nci_prepush: ruff format\nci_prepush: tests\n"
        f"ci_prepush: every cheap gate passed on {head[:12]}; push it.\n"
    )
    assert [command[2] for command, _, _ in runner.calls] == ["ruff", "ruff", "pytest"]


@pytest.mark.feature("prepush-lint-held-folders")
def test_run_lints_only_the_folders_the_repository_holds(repo: Path) -> None:
    _git(repo, "rm", "-r", "-q", "hooks")
    _git(repo, "commit", "-q", "-m", "no hooks")
    runner = _Runner()

    assert ci_prepush.run(repo, "base", runner) == 0

    assert ci_prepush.passed(repo)
    assert [command for command, _, _ in runner.calls if command[2] == "ruff"] == [
        [sys.executable, "-m", "ruff", "check", "scripts/", "tests/"],
        [sys.executable, "-m", "ruff", "format", "--check", "scripts/", "tests/"],
    ]


def test_run_keeps_going_after_a_failure_and_leaves_no_stamp(repo, capsys):
    _commit(repo, {"scripts/alpha.py": "A = 3\n"}, "change")
    runner = _Runner(failing={"ruff"})

    assert ci_prepush.run(repo, "base", runner) == 1

    assert not ci_prepush.passed(repo)
    assert len(runner.calls) == 4
    assert capsys.readouterr().out.endswith(
        "ci_prepush: ruff check, ruff format failed; fix them, commit and run again before pushing.\n"
    )


def test_a_failed_rerun_voids_an_earlier_pass_on_the_same_head(repo):
    assert ci_prepush.run(repo, "base", _Runner()) == 0

    assert ci_prepush.run(repo, "base", _Runner(failing={"pytest", "ruff"})) == 1

    assert not ci_prepush.passed(repo)


def test_a_new_commit_voids_the_stamp(repo):
    assert ci_prepush.run(repo, "base", _Runner()) == 0
    _commit(repo, {"scripts/alpha.py": "A = 4\n"}, "next")

    assert not ci_prepush.passed(repo)


def test_run_refuses_uncommitted_tracked_changes(repo, capsys):
    (repo / "scripts/alpha.py").write_text("A = 5\n")
    runner = _Runner()

    assert ci_prepush.run(repo, "base", runner) == 1

    assert runner.calls == []
    assert not ci_prepush.passed(repo)
    assert (
        capsys.readouterr().out == "ci_prepush: commit or set aside the tracked changes first; the gates grade HEAD.\n"
    )


def test_the_default_base_is_fetched_from_origin_dev(repo, tmp_path):
    origin = tmp_path / "origin.git"
    _git(tmp_path, "init", "-q", "--bare", str(origin))
    _git(repo, "remote", "add", "origin", str(origin))
    _git(repo, "config", "remote.origin.tagOpt", "--tags")
    _git(repo, "push", "-q", "origin", "dev")
    _git(repo, "fetch", "-q", "origin")
    _git(repo, "checkout", "-q", "-b", "work")
    _commit(repo, {"scripts/beta.py": "B = 3\n"}, "change")
    other = tmp_path / "other"
    _git(tmp_path, "clone", "-q", "-b", "dev", str(origin), str(other))
    _git(other, "config", "user.email", "t@example.com")
    _git(other, "config", "user.name", "t")
    _commit(other, {"README.md": "moved\n"}, "dev moves")
    _git(other, "tag", "v9")
    _git(other, "push", "-q", "origin", "dev", "HEAD:refs/heads/side", "v9")
    runner = _Runner()

    assert ci_prepush.run(repo, ci_prepush.BASE, runner) == 0

    assert runner.calls[-1][0][-1] == "tests/test_beta.py"
    assert _git(repo, "rev-parse", "origin/dev") == _git(other, "rev-parse", "HEAD")
    assert _git(repo, "branch", "-r") == "origin/dev"
    assert _git(repo, "tag") == ""


def test_the_stamp_lives_in_the_git_dir(repo):
    assert ci_prepush.stamp_path(repo) == repo.resolve() / ".git" / "ci_prepush"


def test_passed_is_false_outside_a_repository(tmp_path):
    assert not ci_prepush.passed(tmp_path)


@pytest.mark.feature("prepush-changelog-fragments")
@pytest.mark.parametrize(
    ("argv", "base", "options"),
    [
        ([], "origin/dev", {"branch": "", "required": False, "landing": False}),
        (["--base", "base"], "base", {"branch": "", "required": False, "landing": False}),
        (["--landing"], "origin/dev", {"branch": "", "required": False, "landing": True}),
        (
            ["--branch", "eng/one", "--require-fragment"],
            "origin/dev",
            {"branch": "eng/one", "required": True, "landing": False},
        ),
    ],
)
def test_main_runs_in_the_repository_top_level(
    repo: Path, monkeypatch: pytest.MonkeyPatch, argv: list[str], base: str, options: dict[str, object]
) -> None:
    seen: list[tuple[Path, str, dict[str, object]]] = []
    monkeypatch.chdir(repo / "tests")
    monkeypatch.setattr(ci_prepush, "run", lambda root, given, **chosen: seen.append((root, given, chosen)) or 0)

    assert ci_prepush.main(argv) == 0

    assert seen == [(repo.resolve(), base, options)]


@pytest.mark.feature("type-baseline-scoped-refresh")
def test_refresh_types_writes_the_scoped_baseline_against_a_merge_base_snapshot(repo: Path) -> None:
    _git(repo, "checkout", "-q", "-b", "work")
    _commit(repo, {"scripts/beta.py": "B = 2\n"}, "change")
    _git(repo, "checkout", "-q", "base")
    _commit(repo, {"scripts/alpha.py": "A = 3\n"}, "base moves")
    _git(repo, "checkout", "-q", "work")
    seen: list[tuple[list[str], dict[str, str], Path]] = []

    def execute(command: list[str], cwd: Path) -> subprocess.CompletedProcess[str]:
        snapshot = Path(command[command.index("--base") + 1])
        files = {name: (snapshot / name).read_text() for name in ("scripts/alpha.py", "scripts/beta.py")}
        seen.append((command, files, cwd))
        return subprocess.CompletedProcess(command, 3)

    assert ci_prepush.refresh_types(repo, "base", execute) == 3

    [(command, files, cwd)] = seen
    snapshot = command[command.index("--base") + 1]
    assert command == [
        sys.executable,
        "-m",
        "scripts.type_env",
        "--grader",
        str(repo / "scripts/type_gate.py"),
        "--root",
        str(repo),
        "--write",
        "--base",
        snapshot,
        "--head",
        str(repo),
    ]
    assert files == {"scripts/alpha.py": "A = 1\n", "scripts/beta.py": "B = 1\n"}
    assert cwd == repo
    assert Path(snapshot).name == "types-base"
    assert not Path(snapshot).exists()


@pytest.mark.feature("type-baseline-scoped-refresh")
def test_refresh_types_fetches_origin_dev_for_the_default_base(repo: Path, tmp_path: Path) -> None:
    origin = tmp_path / "origin.git"
    _git(tmp_path, "init", "-q", "--bare", str(origin))
    _git(repo, "remote", "add", "origin", str(origin))
    _git(repo, "config", "remote.origin.tagOpt", "--tags")
    _git(repo, "push", "-q", "origin", "dev")
    _git(repo, "fetch", "-q", "origin")
    _git(repo, "checkout", "-q", "-b", "work")
    other = tmp_path / "other"
    _git(tmp_path, "clone", "-q", "-b", "dev", str(origin), str(other))
    _git(other, "config", "user.email", "t@example.com")
    _git(other, "config", "user.name", "t")
    _commit(other, {"README.md": "moved\n"}, "dev moves")
    _git(other, "tag", "v9")
    _git(other, "push", "-q", "origin", "dev", "HEAD:refs/heads/side", "v9")

    assert (
        ci_prepush.refresh_types(repo, ci_prepush.BASE, lambda command, cwd: subprocess.CompletedProcess(command, 0))
        == 0
    )

    assert _git(repo, "rev-parse", "origin/dev") == _git(other, "rev-parse", "HEAD")
    assert _git(repo, "branch", "-r") == "origin/dev"
    assert _git(repo, "tag") == ""


@pytest.mark.feature("local-guard-type-checker-runs")
@pytest.mark.parametrize("value", [None, "false", "1"])
def test_a_type_refresh_without_the_opt_in_starts_no_checker_and_names_the_proof(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], value: str | None
) -> None:
    if value is None:
        monkeypatch.delenv("AGENTIHOOKS_ALLOW_LOCAL_TEST_RUN")
    else:
        monkeypatch.setenv("AGENTIHOOKS_ALLOW_LOCAL_TEST_RUN", value)

    assert ci_prepush.refresh_types(repo, ci_prepush.BASE, lambda *_, **__: pytest.fail("the checker started")) == 1

    said = capsys.readouterr().err
    assert "gh workflow run proofs.yml --ref BRANCH -f proof=type-gate" in said
    assert "Set AGENTIHOOKS_ALLOW_LOCAL_TEST_RUN=true to opt in to local runs." in said


@pytest.mark.feature("type-baseline-scoped-refresh")
@pytest.mark.parametrize(
    ("argv", "base"), [(["--refresh-types"], "origin/dev"), (["--refresh-types", "--base", "base"], "base")]
)
def test_main_refreshes_types_in_the_repository_top_level(
    repo: Path, monkeypatch: pytest.MonkeyPatch, argv: list[str], base: str
) -> None:
    seen: list[tuple[Path, str]] = []
    monkeypatch.chdir(repo / "tests")
    monkeypatch.setattr(ci_prepush, "refresh_types", lambda root, base, *_: seen.append((root, base)) or 7)
    monkeypatch.setattr(ci_prepush, "run", lambda *_: pytest.fail("the cheap gates ran"))

    assert ci_prepush.main(argv) == 7

    assert seen == [(repo.resolve(), base)]


@pytest.mark.parametrize("missing", ["ruff", "pytest"])
def test_missing_gate_tool_names_the_module_and_interpreter(repo, monkeypatch, capsys, missing):
    import importlib.util

    _commit(repo, {"scripts/alpha.py": "A = 3\n"}, "change")
    assert ci_prepush.run(repo, "base", _Runner()) == 0
    capsys.readouterr()
    find_spec = importlib.util.find_spec
    monkeypatch.setattr(importlib.util, "find_spec", lambda name: None if name == missing else find_spec(name))
    runner = _Runner()

    assert ci_prepush.run(repo, "base", runner) == 1

    assert f"missing gate tool {missing}; interpreter: {sys.executable}" in capsys.readouterr().out
    assert not ci_prepush.passed(repo)
    assert all(command[2] != missing for command, _, _ in runner.calls)


CHECKER = Path(ci_changelog_fragments.__file__).read_text()


def _fragments(repo: Path) -> None:
    _commit(
        repo,
        {"scripts/ci_changelog_fragments.py": CHECKER, "changelog.d/README.md": "# Changelog fragments\n"},
        "fragment check",
    )
    _git(repo, "branch", "-f", "base")
    _git(repo, "checkout", "-q", "-b", "eng/one")


def _check_fragments(command: list[str], cwd: Path, env: dict[str, str]) -> subprocess.CompletedProcess[bytes]:
    if "--branch" in command:
        return subprocess.run(command, cwd=cwd, env=env, check=False)
    return subprocess.CompletedProcess(command, 0)


@pytest.mark.feature("prepush-changelog-fragments")
@pytest.mark.parametrize(
    ("name", "text", "refusal"),
    [
        (
            "changelog.d/other.md",
            "### Fixed\n\n- Named off the branch.\n",
            "changelog.d/other.md: a pull request from the branch eng/one adds its fragment as changelog.d/eng-one.md",
        ),
        (
            "changelog.d/eng-one.md",
            "- Opens without a section heading.\n",
            "changelog.d/eng-one.md: its first line is no section heading, so the release notes file its entries under "
            "Changed",
        ),
    ],
)
def test_run_refuses_a_fragment_named_off_the_branch_or_opening_without_a_section_heading(
    repo: Path, capfd: pytest.CaptureFixture[str], name: str, text: str, refusal: str
) -> None:
    _fragments(repo)
    _commit(repo, {name: text}, "fragment")

    assert ci_prepush.run(repo, "base", _check_fragments) == 1

    assert not ci_prepush.passed(repo)
    out = capfd.readouterr().out
    assert f"ci_prepush: changelog fragments\nChangelog fragments: 1 added, 1 problems\n::error::{refusal}\n" in out
    assert out.endswith("ci_prepush: changelog fragments failed; fix them, commit and run again before pushing.\n")


@pytest.mark.feature("prepush-changelog-fragments")
def test_run_passes_a_fragment_named_from_the_branch_under_a_section_heading(
    repo: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    _fragments(repo)
    _commit(repo, {"changelog.d/eng-one.md": "### Fixed\n\n- Well formed.\n"}, "fragment")

    assert ci_prepush.run(repo, "base", _check_fragments) == 0

    assert ci_prepush.passed(repo)
    head = _git(repo, "rev-parse", "HEAD")
    assert _untimed(capfd.readouterr().out).endswith(
        "ci_prepush: changelog fragments\nChangelog fragments: 1 added, 0 problems\n"
        f"ci_prepush: every cheap gate passed on {head[:12]}; push it.\n"
    )


@pytest.mark.feature("prepush-changelog-fragments")
def test_run_ignores_an_inherited_pull_request_event_name(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("GITHUB_EVENT_NAME", "pull_request")
    _fragments(repo)
    _commit(repo, {"README.md": "No fragment yet.\n"}, "change")
    environments: list[dict[str, str]] = []

    def execute(command: list[str], cwd: Path, env: dict[str, str]) -> subprocess.CompletedProcess[bytes]:
        environments.append(env)
        return _check_fragments(command, cwd, env)

    assert ci_prepush.run(repo, "base", execute) == 0

    assert "ci_prepush: changelog fragments\nChangelog fragments: 0 added, 0 problems\n" in capfd.readouterr().out
    assert len(environments) == 4
    assert all("GITHUB_EVENT_NAME" not in env for env in environments)


@pytest.mark.feature("prepush-changelog-fragments")
def test_run_refuses_with_the_base_tip_checker_a_fragment_the_branch_point_checker_accepts(
    repo: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    _commit(
        repo,
        {"scripts/ci_changelog_fragments.py": "raise SystemExit(0)\n", "changelog.d/README.md": "# Fragments\n"},
        "lenient fragment check",
    )
    _git(repo, "branch", "-f", "base")
    _git(repo, "checkout", "-q", "-b", "eng/one")
    _commit(repo, {"changelog.d/eng-one.md": "## Fixed\n\n- Two hash heading.\n"}, "fragment")
    _git(repo, "checkout", "-q", "base")
    _commit(repo, {"scripts/ci_changelog_fragments.py": CHECKER}, "fragment check requires section headings")
    _git(repo, "checkout", "-q", "eng/one")

    assert ci_prepush.run(repo, "base", _check_fragments) == 1

    assert (
        "::error::changelog.d/eng-one.md: its first line is no section heading, so the release notes file its entries "
        "under Changed\n" in capfd.readouterr().out
    )


@pytest.mark.feature("prepush-changelog-fragments")
def test_plan_grades_fragments_with_the_base_tip_checker_over_the_merge_base_fragments(
    repo: Path, tmp_path: Path
) -> None:
    _fragments(repo)
    _commit(
        repo,
        {"changelog.d/eng-one.md": "### Fixed\n\n- Planned.\n", "scripts/ci_changelog_fragments.py": "HEAD = 1\n"},
        "change",
    )
    _git(repo, "checkout", "-q", "base")
    _commit(
        repo,
        {"changelog.d/later.md": "### Fixed\n\n- Later.\n", "scripts/ci_changelog_fragments.py": "TIP = 1\n"},
        "base moves",
    )
    _git(repo, "checkout", "-q", "eng/one")
    grade = tmp_path / "grade"
    grade.mkdir()

    steps = dict(ci_prepush.plan(repo, "base", grade))

    base = grade / "fragments-base"
    assert steps["changelog fragments"] == [
        sys.executable,
        "-I",
        str(grade / "ci_changelog_fragments.py"),
        "--base",
        str(base),
        "--head",
        str(repo),
        "--branch",
        "eng/one",
    ]
    assert (grade / "ci_changelog_fragments.py").read_text() == "TIP = 1\n"
    assert sorted(path.relative_to(base).as_posix() for path in base.rglob("*") if path.is_file()) == [
        "changelog.d/README.md"
    ]
    assert _git(repo, "status", "--porcelain") == ""


@pytest.mark.feature("prepush-changelog-fragments")
@pytest.mark.parametrize(
    ("tracked", "base", "branch"),
    [
        ("eng/pr", "origin/dev", "eng/pr"),
        ("dev", "origin/dev", "eng/one"),
        ("dev", "refs/remotes/origin/dev", "eng/one"),
        ("dev", "dev", "eng/one"),
    ],
)
def test_plan_names_the_fragment_from_the_remote_branch_the_checkout_tracks_unless_it_is_the_base(
    repo: Path, tmp_path: Path, tracked: str, base: str, branch: str
) -> None:
    _fragments(repo)
    _git(repo, "remote", "add", "origin", str(tmp_path / "origin.git"))
    _git(repo, "update-ref", "refs/remotes/origin/dev", "base")
    _git(repo, "update-ref", f"refs/remotes/origin/{tracked}", "base")
    _git(repo, "branch", "--set-upstream-to=origin/dev", "dev")
    _git(repo, "branch", f"--set-upstream-to=origin/{tracked}")
    grade = tmp_path / "grade"
    grade.mkdir()

    steps = dict(ci_prepush.plan(repo, base, grade))

    assert steps["changelog fragments"][-2:] == ["--branch", branch]


@pytest.mark.feature("prepush-changelog-fragments")
def test_plan_leaves_out_the_fragment_step_on_a_detached_head(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _fragments(repo)
    _commit(repo, {"changelog.d/other.md": "- Unheaded and named off the branch.\n"}, "fragment")
    _git(repo, "checkout", "-q", "--detach")

    assert [name for name, _ in ci_prepush.plan(repo, "base", tmp_path / "grade")] == [
        "ruff check",
        "ruff format",
        "size limits",
    ]
    assert capsys.readouterr().out == (
        "ci_prepush: changelog fragments skipped; HEAD is on no branch to name the fragment from.\n"
    )


@pytest.mark.feature("prepush-changelog-fragments")
def test_plan_leaves_out_the_fragment_step_where_the_base_holds_no_checker(
    repo: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _commit(repo, {"changelog.d/README.md": "# Changelog fragments\n"}, "fragments without a check")
    _git(repo, "branch", "-f", "base")
    _commit(repo, {"changelog.d/other.md": "- Unheaded and named off the branch.\n"}, "fragment")

    assert [name for name, _ in ci_prepush.plan(repo, "base", tmp_path / "grade")] == [
        "ruff check",
        "ruff format",
        "size limits",
    ]
    assert capsys.readouterr().out == ""


@pytest.mark.feature("prepush-changelog-fragments")
@pytest.mark.parametrize(
    ("text", "review", "code", "verdict"),
    [
        ("### Added\n\n- Builds on the dependency.\n", {}, 0, "Changelog fragments: 1 added, 0 problems\n"),
        (
            "- Builds on the dependency without a heading.\n",
            {},
            1,
            "Changelog fragments: 1 added, 1 problems\n::error::changelog.d/eng-one.md: its first line is no section "
            "heading, so the release notes file its entries under Changed\n",
        ),
        (
            "### Added\n\n- Builds on the dependency.\n",
            {"scripts/beta.py": "B = 2\n"},
            0,
            "Changelog fragments: 1 added, 0 problems\n",
        ),
    ],
    ids=["well-formed", "unheaded", "dependency-moved"],
)
def test_run_counts_the_fragment_of_an_open_dependency_as_base(
    repo: Path, capfd: pytest.CaptureFixture[str], text: str, review: dict[str, str], code: int, verdict: str
) -> None:
    _fragments(repo)
    _git(repo, "checkout", "-q", "-b", "eng/dep", "base")
    _commit(repo, {"changelog.d/eng-dep.md": "### Added\n\n- The dependency.\n"}, "dependency")
    _git(repo, "update-ref", "refs/remotes/origin/eng/dep", "HEAD")
    _git(repo, "checkout", "-q", "-B", "eng/one")
    _commit(repo, {"changelog.d/eng-one.md": text}, "stacked on the dependency")
    if review:
        _git(repo, "checkout", "-q", "eng/dep")
        _commit(repo, review, "review fix on the dependency")
        _git(repo, "update-ref", "refs/remotes/origin/eng/dep", "HEAD")
        _git(repo, "checkout", "-q", "eng/one")

    assert ci_prepush.run(repo, "base", _check_fragments) == code

    assert f"ci_prepush: changelog fragments\n{verdict}" in capfd.readouterr().out


@pytest.mark.feature("prepush-changelog-fragments")
def test_plan_writes_into_the_base_only_the_own_fragments_of_open_dependencies(repo: Path, tmp_path: Path) -> None:
    _commit(repo, {"changelog.d/eng-old.md": "### Added\n\n- A dependency dev merged.\n"}, "eng/old")
    _git(repo, "update-ref", "refs/remotes/origin/eng/old", "HEAD")
    _git(repo, "rm", "-q", "changelog.d/eng-old.md")
    _git(repo, "commit", "-q", "-m", "release")
    _fragments(repo)
    _git(repo, "remote", "add", "origin", str(tmp_path / "origin.git"))
    _git(repo, "checkout", "-q", "-b", "eng/side", "base")
    _commit(repo, {"changelog.d/eng-side.md": "### Added\n\n- Open work HEAD does not hold.\n"}, "eng/side")
    _git(repo, "update-ref", "refs/remotes/origin/eng/side", "HEAD")
    _git(repo, "checkout", "-q", "eng/one")
    for name, files in (
        ("eng/dep", {"changelog.d/eng-dep.md": "### Added\n\n- An open dependency.\n"}),
        ("eng/bare", {"scripts/alpha.py": "A = 2\n"}),
        ("eng/prior", {"changelog.d/eng-prior.md": "### Added\n\n- The branch the checkout continues.\n"}),
        ("eng/one", {"changelog.d/eng-one.md": "### Added\n\n- The pushed branch's earlier push.\n"}),
        ("eng/top", {"changelog.d/eng-top.md": "### Added\n\n- An open dependency listed after the pushed branch.\n"}),
    ):
        _commit(repo, files, name)
        _git(repo, "update-ref", f"refs/remotes/origin/{name}", "HEAD")
    _commit(repo, {"changelog.d/eng-old.md": "### Added\n\n- A dependency dev merged.\n"}, "brings back a released one")
    _git(repo, "update-ref", "refs/remotes/origin/dev", "base")
    _git(repo, "branch", "--set-upstream-to=origin/dev", "dev")
    _git(repo, "branch", "--set-upstream-to=origin/eng/prior")
    grade = tmp_path / "grade"
    grade.mkdir()

    steps = dict(ci_prepush.plan(repo, "base", grade, branch="eng/one"))

    base = grade / "fragments-base"
    assert steps["changelog fragments"][-2:] == ["--branch", "eng/one"]
    assert sorted(path.relative_to(base).as_posix() for path in base.rglob("*") if path.is_file()) == [
        "changelog.d/README.md",
        "changelog.d/eng-dep.md",
        "changelog.d/eng-top.md",
    ]


@pytest.mark.feature("prepush-changelog-fragments")
@pytest.mark.parametrize(
    ("inherited", "code", "verdict"),
    [
        ({}, 0, "Changelog fragments: 1 added, 0 problems\n"),
        (
            {"changelog.d/predecessor.md": "### Fixed\n\n- The predecessor's entry.\n"},
            1,
            "Changelog fragments: 2 added, 1 problems\n::error::changelog.d/predecessor.md: a pull request from the "
            "branch engineer-test adds its fragment as changelog.d/engineer-test.md\n",
        ),
    ],
    ids=["own-fragment", "inherited-fragment"],
)
def test_run_names_the_fragment_after_the_pushed_branch_over_the_one_the_checkout_continues(
    repo: Path, tmp_path: Path, capfd: pytest.CaptureFixture[str], inherited: dict[str, str], code: int, verdict: str
) -> None:
    _fragments(repo)
    _git(repo, "remote", "add", "origin", str(tmp_path / "origin.git"))
    _commit(repo, {"scripts/alpha.py": "A = 2\n", **inherited}, "predecessor work")
    _git(repo, "update-ref", "refs/remotes/origin/predecessor", "HEAD")
    _git(repo, "checkout", "-q", "-b", "engineer-test")
    _git(repo, "branch", "--set-upstream-to=origin/predecessor")
    _commit(repo, {"changelog.d/engineer-test.md": "### Fixed\n\n- The successor's entry.\n"}, "successor work")

    assert ci_prepush.run(repo, "base", _check_fragments, branch="engineer-test") == code

    assert f"ci_prepush: changelog fragments\n{verdict}" in capfd.readouterr().out


@pytest.mark.feature("prepush-changelog-fragments")
def test_run_requires_the_fragment_of_the_named_branch_when_asked(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("GITHUB_EVENT_NAME", "push")
    _fragments(repo)
    _commit(repo, {"README.md": "No fragment yet.\n"}, "change")
    environments: list[dict[str, str]] = []

    def execute(command: list[str], cwd: Path, env: dict[str, str]) -> subprocess.CompletedProcess[bytes]:
        environments.append(env)
        return _check_fragments(command, cwd, env)

    assert ci_prepush.run(repo, "base", execute, branch="eng/one", required=True) == 1

    assert (
        "ci_prepush: changelog fragments\nChangelog fragments: 0 added, 1 problems\n::error::changelog.d/eng-one.md: a "
        "pull request from the branch eng/one adds no fragment at this path\n" in capfd.readouterr().out
    )
    assert [env.get("GITHUB_EVENT_NAME") for env in environments] == [None, None, None, "pull_request"]


@pytest.mark.feature("prepush-changelog-fragments")
def test_run_leaves_out_the_fragment_step_where_the_merge_base_holds_no_changelog_folder(
    repo: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    point = _git(repo, "rev-parse", "HEAD")
    _fragments(repo)
    _git(repo, "checkout", "-q", "-B", "eng/one", point)
    _commit(repo, {"changelog.d/eng-one.md": "### Fixed\n\n- Cut before the folder.\n"}, "fragment")

    assert ci_prepush.run(repo, "base", _check_fragments) == 0

    out = capfd.readouterr().out
    assert (
        f"ci_prepush: changelog fragments skipped; the merge base {point[:12]} holds no changelog.d to grade against.\n"
        in out
    )
    assert "ci_prepush: changelog fragments\n" not in out


@pytest.mark.feature("prepush-changelog-fragments")
def test_the_reference_shows_every_stage_in_plan_order(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("AGENTIHOOKS_ALLOW_LOCAL_TEST_RUN", "false")
    _commit(repo, {"scripts/no_comments.py": "", "scripts/type_gate.py": ""}, "graders")
    _fragments(repo)
    _commit(repo, dict.fromkeys(ci_prepush.GATE_GRADERS, "G = 1\n"), "gate graders")
    _release(repo, _git(repo, "rev-parse", "HEAD"))
    page = (Path(__file__).resolve().parents[1] / "docs" / "reference" / "prepush-gate.md").read_text()
    sample = page.split("```text\n", 1)[1].split("```", 1)[0]
    shown = [
        line.removeprefix("ci_prepush: ") for line in _untimed(sample).splitlines() if line.startswith("ci_prepush: ")
    ]
    grade = tmp_path / "grade"
    grade.mkdir()

    assert shown[:-1] == [name for name, _ in ci_prepush.plan(repo, "base", grade)]
    assert shown[-1] == "every cheap gate passed on 1a2b3c4d5e6f; push it."


GITHUB = "https://github.com/the-cloud-clockwork/agentihooks.git"
PULL = {"url": "https://github.com/the-cloud-clockwork/agentihooks/pull/1", "mergeQueueEntry": None}


def _pull_requests(
    monkeypatch: pytest.MonkeyPatch, answer: list[dict[str, Any]] | SwarmError
) -> list[tuple[str, dict[str, str], float]]:
    reads: list[tuple[str, dict[str, str], float]] = []

    def graphql(query: str, variables: dict[str, str], timeout: float) -> dict[str, Any]:
        reads.append((query, variables, timeout))
        if isinstance(answer, SwarmError):
            raise answer
        return {"repository": {"pullRequests": {"nodes": answer, "pageInfo": {"hasNextPage": False}}}}

    monkeypatch.setattr(merge_queue, "graphql", graphql)
    return reads


@pytest.mark.feature("prepush-changelog-fragment-required-on-open-pull-request")
def test_run_refuses_a_branch_whose_open_pull_request_adds_no_fragment_of_its_own(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    _fragments(repo)
    _git(repo, "remote", "add", "origin", GITHUB)
    _commit(repo, {"README.md": "No fragment yet.\n"}, "change")
    reads = _pull_requests(monkeypatch, [PULL])

    assert ci_prepush.run(repo, "base", _check_fragments) == 1

    assert not ci_prepush.passed(repo)
    assert reads == [
        (publish_queue.QUERY, {"owner": "the-cloud-clockwork", "name": "agentihooks", "branch": "eng/one"}, 3)
    ]
    assert "pullRequests(headRefName: $branch, states: OPEN," in publish_queue.QUERY
    out = capfd.readouterr().out
    assert (
        "ci_prepush: changelog fragments\nChangelog fragments: 0 added, 1 problems\n"
        "::error::changelog.d/eng-one.md: a pull request from the branch eng/one adds no fragment at this path\n" in out
    )
    assert out.endswith("ci_prepush: changelog fragments failed; fix them, commit and run again before pushing.\n")


@pytest.mark.feature("prepush-changelog-fragment-required-on-open-pull-request")
def test_run_passes_a_branch_whose_open_pull_request_adds_its_own_fragment(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    _fragments(repo)
    _git(repo, "remote", "add", "origin", GITHUB)
    _commit(repo, {"changelog.d/eng-one.md": "### Fixed\n\n- Its own fragment.\n"}, "fragment")
    _pull_requests(monkeypatch, [PULL])

    assert ci_prepush.run(repo, "base", _check_fragments) == 0

    assert ci_prepush.passed(repo)
    head = _git(repo, "rev-parse", "HEAD")
    assert _untimed(capfd.readouterr().out).endswith(
        "ci_prepush: changelog fragments\nChangelog fragments: 1 added, 0 problems\n"
        f"ci_prepush: every cheap gate passed on {head[:12]}; push it.\n"
    )


@pytest.mark.feature("prepush-changelog-fragment-required-on-open-pull-request")
@pytest.mark.parametrize(
    ("answer", "notices"),
    [
        ([], []),
        (
            SwarmError("GitHub API: timed out"),
            [
                "ci_prepush: changelog fragments graded as before a pull request; GitHub did not answer: "
                "GitHub API: timed out"
            ],
        ),
    ],
    ids=["no-pull-request", "github-cannot-answer"],
)
def test_run_passes_a_branch_without_a_fragment_before_its_pull_request_opens_or_when_github_cannot_answer(
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
    capfd: pytest.CaptureFixture[str],
    answer: list[dict[str, Any]] | SwarmError,
    notices: list[str],
) -> None:
    _fragments(repo)
    _git(repo, "remote", "add", "origin", GITHUB)
    _commit(repo, {"README.md": "No fragment yet.\n"}, "change")
    _pull_requests(monkeypatch, answer)

    assert ci_prepush.run(repo, "base", _check_fragments) == 0

    assert ci_prepush.passed(repo)
    out = capfd.readouterr().out
    assert [line for line in out.splitlines() if "GitHub did not answer" in line] == notices
    assert "ci_prepush: changelog fragments\nChangelog fragments: 0 added, 0 problems\n" in out


@pytest.mark.feature("prepush-changelog-fragment-required-on-open-pull-request")
def test_run_asked_to_require_the_fragment_reads_no_pull_request(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    _fragments(repo)
    _git(repo, "remote", "add", "origin", GITHUB)
    _commit(repo, {"README.md": "No fragment yet.\n"}, "change")
    reads = _pull_requests(monkeypatch, [])

    assert ci_prepush.run(repo, "base", _check_fragments, required=True) == 1

    assert reads == []
    assert (
        "::error::changelog.d/eng-one.md: a pull request from the branch eng/one adds no fragment at this path\n"
        in capfd.readouterr().out
    )


@pytest.mark.feature("prepush-changelog-fragment-required-on-open-pull-request")
def test_run_reads_no_pull_request_for_a_remote_outside_github(
    repo: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    _fragments(repo)
    _git(repo, "remote", "add", "origin", "https://gitlab.com/the-cloud-clockwork/agentihooks.git")
    _commit(repo, {"README.md": "No fragment yet.\n"}, "change")
    reads = _pull_requests(monkeypatch, [PULL])

    assert ci_prepush.run(repo, "base", _check_fragments) == 0

    assert reads == []
    assert "ci_prepush: changelog fragments\nChangelog fragments: 0 added, 0 problems\n" in capfd.readouterr().out


def test_snapshot_stops_when_the_revision_cannot_be_read(repo: Path, tmp_path: Path) -> None:
    with pytest.raises(subprocess.CalledProcessError) as raised:
        ci_prepush._snapshot(repo, "no-such-revision", tmp_path / "snapshot")

    assert "read-tree" in raised.value.cmd


def test_snapshot_stops_when_its_files_cannot_be_written(repo: Path, tmp_path: Path) -> None:
    (tmp_path / "snapshot").write_text("")

    with pytest.raises(subprocess.CalledProcessError) as raised:
        ci_prepush._snapshot(repo, "base", tmp_path / "snapshot")

    assert "checkout-index" in raised.value.cmd


HINTLESS = "def load(path):\n    return path\n"
SWALLOWS = "try:\n    K = 1\nexcept Exception:\n    K = 2\n"
EXCEPTIONS = "tests/SWALLOWED_EXCEPTIONS_ALLOWLIST.json"


def _release(repo: Path, revision: str) -> None:
    message = f"Promote green dev to main\n\nGraded dev revision: {revision}"
    main = _git(repo, "commit-tree", _git(repo, "rev-parse", "HEAD^{tree}"), "-m", message)
    _git(repo, "update-ref", "refs/remotes/origin/main", main)


@pytest.fixture
def released(repo: Path) -> Path:
    _commit(repo, {**dict.fromkeys(ci_prepush.GATE_GRADERS, "G = 1\n"), EXCEPTIONS: "{}\n"}, "graders")
    _release(repo, _git(repo, "rev-parse", "HEAD"))
    _git(repo, "branch", "-f", "base")
    return repo


def _gate_lint(repo: Path, grade: Path) -> int:
    command = dict(ci_prepush.plan(repo, "base", grade))["gate lint"]
    assert command[:3] == [sys.executable, "-m", "scripts.ci_prepush.gate_lint"]
    return gate_lint.main(command[3:])


@pytest.mark.feature("prepush-gate-lint")
def test_a_pushed_file_that_breaks_a_design_rule_since_the_release_is_refused(
    released: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _commit(released, {"scripts/alpha.py": HINTLESS}, "hintless")

    assert _gate_lint(released, tmp_path / "grade") == 1

    assert capsys.readouterr().out == (
        "design rules: 1 errors in 1 pushed files\n"
        "::error::untyped: scripts/alpha.py::load lacks type hints on path, return\n"
        "swallowed exceptions: 0 errors in 1 pushed files\n"
        "line limits: 0 errors in 1 pushed files\n"
    )


@pytest.mark.feature("prepush-released-feature-map")
@pytest.mark.parametrize(
    ("pushed", "refusal"),
    [
        (LOGIN_MAP.replace("Login works.", "Login works well."), ""),
        (
            LOGIN_MAP.replace("Login works.", "Login w\\u006frks."),
            "ValueError: feature map serialization churn in unchanged entries: ['login']\n",
        ),
        (
            LOGIN_MAP.replace('"id": "login"', '"id": "signin"'),
            "ValueError: removed feature needs a retired record: ['login']\n",
        ),
    ],
    ids=["edited", "rewritten", "removed"],
)
def test_a_pushed_feature_map_is_compared_with_the_released_one(
    mapped: Path, tmp_path: Path, pushed: str, refusal: str
) -> None:
    _release(mapped, _git(mapped, "rev-parse", "HEAD"))
    _commit(mapped, {"feature-map.json": pushed}, "map")

    step = dict(ci_prepush.plan(mapped, "base", tmp_path / "grade"))["released feature map"]
    result = subprocess.run(step, cwd=mapped, capture_output=True, text=True, check=False)

    assert result.returncode == bool(refusal), result.stderr
    assert result.stderr.endswith(refusal)


@pytest.mark.feature("prepush-released-feature-map")
def test_the_released_map_is_read_only_for_a_push_that_touches_the_map_of_a_clone_that_names_a_release(
    mapped: Path, tmp_path: Path
) -> None:
    _commit(mapped, {"feature-map.json": LOGIN_MAP.replace("works", "holds")}, "no release named")
    assert "released feature map" not in dict(ci_prepush.plan(mapped, "base", tmp_path / "unnamed"))

    _release(mapped, _git(mapped, "rev-parse", "HEAD"))
    _git(mapped, "branch", "-f", "base")
    _commit(mapped, {"scripts/beta.py": "B = 2\n"}, "no map")
    assert "released feature map" not in dict(ci_prepush.plan(mapped, "base", tmp_path / "untouched"))

    _commit(mapped, {"feature-map.d/new.json": "{}\n"}, "fragment")
    assert "released feature map" in dict(ci_prepush.plan(mapped, "base", tmp_path / "fragment"))


@pytest.mark.feature("prepush-released-feature-map")
@pytest.mark.parametrize(("status", "planned"), [("watching", True), ("kept", True), ("retired", False)])
def test_the_released_map_step_is_left_out_once_its_hold_is_retired(
    mapped: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, status: str, planned: bool
) -> None:
    from scripts.swarm import hold_expiry
    from tests.store_double import StoreDouble

    redis, name = StoreDouble(), "_released_map_step"
    metric = hold_expiry.HOLDS[name].metric
    redis.set(f"{hold_expiry.KEY}:{name}", f'{{"metric": "{metric}", "status": "{status}"}}')
    monkeypatch.setattr(ci_prepush, "_redis", lambda: redis)
    _release(mapped, _git(mapped, "rev-parse", "HEAD"))
    _commit(mapped, {"feature-map.d/new.json": "{}\n"}, "fragment")

    assert ("released feature map" in dict(ci_prepush.plan(mapped, "base", tmp_path / "grade"))) is planned


def _with_entry(origin: str) -> str:
    entry = {
        "id": "signup",
        "origin": origin,
        "ordered_at": "2026-12-24",
        "ledger_item": "ledger:rig/tasks/t1",
        "behaviour": "Signup works.",
        "seam": "signup",
        "tests": ["tests/test_signup.py::test_signup"],
    }
    return json.dumps({"features": [*json.loads(LOGIN_MAP)["features"], entry]})


SIGNUP = {"tests/test_signup.py": QUOTED.replace("login", "signup")}


def _changed_entries(root: Path, grade: Path) -> subprocess.CompletedProcess[str]:
    step = dict(ci_prepush.plan(root, "base", grade)).get("changed feature entries")
    assert step is not None, "the push check plans no step over the changed feature entries"
    return subprocess.run(step, cwd=root, capture_output=True, text=True, check=False)


@pytest.mark.feature("prepush-changed-map-entries")
@pytest.mark.parametrize("clone", ["no release", "release", "retired hold"])
def test_a_pushed_operator_entry_without_the_operators_words_is_refused(
    mapped: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, clone: str
) -> None:
    from scripts.swarm import hold_expiry
    from tests.store_double import StoreDouble

    redis, name = StoreDouble(), "_released_map_step"
    status = "retired" if clone == "retired hold" else "watching"
    record = {"metric": hold_expiry.HOLDS[name].metric, "status": status}
    redis.set(f"{hold_expiry.KEY}:{name}", json.dumps(record))
    monkeypatch.setattr(ci_prepush, "_redis", lambda: redis)
    if clone != "no release":
        _release(mapped, _git(mapped, "rev-parse", "HEAD"))
    _commit(mapped, {"feature-map.json": _with_entry("operator"), **SIGNUP}, "entry")

    planned = dict(ci_prepush.plan(mapped, "base", tmp_path / "plan"))
    result = _changed_entries(mapped, tmp_path / "grade")

    assert ("released feature map" in planned) is (clone == "release")
    assert result.returncode == 1
    assert result.stderr.endswith("ValueError: signup: requires operator_words\n")


@pytest.mark.feature("prepush-changed-map-entries")
def test_the_changed_entries_step_runs_only_for_a_push_that_touches_the_map(mapped: Path, tmp_path: Path) -> None:
    _commit(mapped, {"scripts/beta.py": "B = 2\n"}, "no map")
    assert "changed feature entries" not in dict(ci_prepush.plan(mapped, "base", tmp_path / "untouched"))

    _commit(mapped, {"feature-map.json": _with_entry("regression"), **SIGNUP}, "entry")
    result = _changed_entries(mapped, tmp_path / "touched")

    assert result.returncode == 0, result.stderr
    assert result.stdout == "Changed feature entries: 1 entries pass the entry checks\n"


@pytest.mark.feature("prepush-changed-map-entries")
def test_a_push_does_not_answer_for_an_entry_dev_repaired_after_the_branch_left_it(
    mapped: Path, tmp_path: Path
) -> None:
    broken = json.loads(LOGIN_MAP)
    broken["features"][0]["origin"] = "operator"
    _commit(mapped, {"feature-map.json": json.dumps(broken)}, "broken on dev")
    _git(mapped, "checkout", "-q", "-B", "base")
    _commit(mapped, {"feature-map.json": LOGIN_MAP}, "repaired on dev")
    _git(mapped, "checkout", "-q", "-B", "work", "HEAD~1")
    signup = json.loads(_with_entry("regression"))["features"][1]
    _commit(mapped, {"feature-map.json": json.dumps({"features": [*broken["features"], signup]}), **SIGNUP}, "entry")

    result = _changed_entries(mapped, tmp_path / "grade")

    assert result.returncode == 0, result.stderr


@pytest.mark.feature("prepush-gate-lint")
def test_a_pushed_file_that_swallows_an_exception_is_refused(
    released: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _commit(released, {"hooks/guard.py": SWALLOWS}, "swallow")

    assert _gate_lint(released, tmp_path / "grade") == 1

    out = capsys.readouterr().out
    assert "design rules: 0 errors in 1 pushed files\nswallowed exceptions: 2 errors in 1 pushed files\n" in out
    assert "::error::hooks/guard.py has 1 BLE001 hits; the base allowlist allows 0\n" in out


@pytest.mark.feature("prepush-gate-lint")
def test_a_pushed_swarm_command_file_at_its_line_limit_is_refused(
    released: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    limit = gate_lint.LINE_LIMITS["scripts/swarm/cli.py"]
    _commit(released, {"scripts/swarm/cli.py": "K = 1\n" * (limit - 1)}, "one line below the limit")
    assert _gate_lint(released, tmp_path / "below") == 0
    assert "line limits: 0 errors in 1 pushed files\n" in capsys.readouterr().out

    _commit(released, {"scripts/swarm/cli.py": "K = 1\n" * limit}, "at the limit")
    assert _gate_lint(released, tmp_path / "at") == 1
    assert (
        "line limits: 1 errors in 1 pushed files\n"
        f"::error::scripts/swarm/cli.py has {limit} lines and must stay below {limit}; "
        "move the addition into the module it calls\n"
    ) in capsys.readouterr().out


@pytest.mark.feature("prepush-gate-lint")
def test_errors_in_files_the_push_leaves_alone_do_not_hold_it(
    released: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _commit(released, {"scripts/beta.py": HINTLESS, "hooks/other.py": SWALLOWS}, "someone else on dev")
    _git(released, "branch", "-f", "base")
    _commit(released, {"scripts/alpha.py": "A = 2\n"}, "mine")

    assert _gate_lint(released, tmp_path / "grade") == 0

    assert capsys.readouterr().out == (
        "design rules: 0 errors in 1 pushed files\nswallowed exceptions: 0 errors in 1 pushed files\n"
        "line limits: 0 errors in 1 pushed files\n"
    )


@pytest.mark.feature("prepush-gate-lint")
def test_a_check_that_cannot_run_says_so_and_lets_the_push_through(
    released: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    _commit(released, {"scripts/alpha.py": "def broken(:\n"}, "broken")
    monkeypatch.setattr(gate_lint, "version", {"ruff": "0.0.1"}.__getitem__)

    assert _gate_lint(released, tmp_path / "grade") == 0

    out = capsys.readouterr().out
    assert "design rules could not run, so only the gate holds them: invalid syntax" in out
    assert (
        f"swallowed exceptions could not run, so only the gate holds them: it needs ruff {gate_lint.RUFF_VERSION}, "
        "found 0.0.1\n" in out
    )


@pytest.mark.feature("prepush-gate-lint")
@pytest.mark.parametrize("side", ["release", "push"])
def test_a_missing_exception_allowlist_lets_the_push_through(
    released: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str], side: str
) -> None:
    _git(released, "rm", "-q", EXCEPTIONS)
    _git(released, "commit", "-q", "-m", "no allowlist")
    if side == "release":
        _release(released, _git(released, "rev-parse", "HEAD"))
    _commit(released, {"scripts/alpha.py": "A = 2\n", **({EXCEPTIONS: "{}\n"} if side == "release" else {})}, "change")

    assert _gate_lint(released, tmp_path / "grade") == 0

    assert (
        "swallowed exceptions could not run, so only the gate holds them: the release or the push has no "
        f"{EXCEPTIONS}\n" in capsys.readouterr().out
    )


@pytest.mark.feature("prepush-gate-lint")
def test_the_gate_lint_is_left_out_with_a_notice_without_a_readable_release(
    released: Path, tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    _commit(released, {"scripts/alpha.py": HINTLESS}, "hintless")
    notice = "ci_prepush: gate lint skipped; origin/main names no released dev revision this clone holds.\n"

    _release(released, "0" * 40)
    assert "gate lint" not in dict(ci_prepush.plan(released, "base", tmp_path / "unknown"))
    assert capfd.readouterr() == (notice, "")

    _git(released, "update-ref", "-d", "refs/remotes/origin/main")
    assert "gate lint" not in dict(ci_prepush.plan(released, "base", tmp_path / "absent"))
    assert capfd.readouterr() == (notice, "")


@pytest.mark.feature("prepush-gate-lint")
def test_a_release_named_in_the_first_line_of_mains_message_is_read(released: Path) -> None:
    head = _git(released, "rev-parse", "HEAD")
    main = _git(released, "commit-tree", "HEAD^{tree}", "-m", f"Graded dev revision: {head}")
    _git(released, "update-ref", "refs/remotes/origin/main", main)

    assert ci_prepush._release(released) == head


@pytest.mark.feature("prepush-gate-lint")
def test_a_pushed_file_is_compared_with_its_text_in_the_release(released: Path, tmp_path: Path) -> None:
    _commit(released, {"scripts/beta.py": HINTLESS}, "hintless before the release")
    _release(released, _git(released, "rev-parse", "HEAD"))
    _git(released, "branch", "-f", "base")
    _git(released, "mv", "scripts/alpha.py", "scripts/moved.py")
    _commit(released, {"scripts/beta.py": f"{HINTLESS}\n\nB = 2\n"}, "beside the old function")
    grade = tmp_path / "grade"

    command = dict(ci_prepush.plan(released, "base", grade))["gate lint"]

    assert command[3:] == [
        "--base",
        str(grade / "release"),
        "--head",
        str(released),
        "scripts/alpha.py",
        "scripts/beta.py",
        "scripts/moved.py",
    ]
    assert gate_lint.main(command[3:]) == 0


@pytest.mark.feature("prepush-gate-lint")
@pytest.mark.parametrize("missing", ["--base", "--head"])
def test_the_gate_lint_needs_both_trees(
    released: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str], missing: str
) -> None:
    given = {"--base": str(tmp_path), "--head": str(released)}
    given.pop(missing)

    with pytest.raises(SystemExit) as exited:
        gate_lint.main([*next(iter(given.items())), "scripts/alpha.py"])

    assert exited.value.code == 2
    assert f"the following arguments are required: {missing}\n" in capsys.readouterr().err


@pytest.mark.feature("prepush-gate-lint")
def test_the_gate_lint_is_left_out_silently_for_a_push_without_python_or_a_repository_without_its_graders(
    released: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    _commit(released, {"README.md": "x\n"}, "docs")
    assert "gate lint" not in dict(ci_prepush.plan(released, "base", tmp_path / "docs"))

    _git(released, "rm", "-q", "scripts/design_rules.py")
    _git(released, "commit", "-q", "-m", "no grader")
    assert "gate lint" not in dict(ci_prepush.plan(released, "base", tmp_path / "graders"))
    assert "gate lint" not in capsys.readouterr().out


@pytest.mark.feature("prepush-gate-lint")
def test_a_run_on_the_default_base_fetches_dev_and_the_newest_release(
    released: Path, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    origin = tmp_path / "origin.git"
    _git(released, "clone", "-q", "--bare", str(released), str(origin))
    _git(released, "remote", "add", "origin", str(origin))
    main = _git(released, "rev-parse", "origin/main")
    _git(released, "push", "-q", "origin", f"{main}:refs/heads/main")
    _git(released, "update-ref", "-d", "refs/remotes/origin/main")
    _commit(released, {"scripts/alpha.py": "A = 2\n"}, "change")

    assert ci_prepush.run(released, ci_prepush.BASE, _Runner()) == 0

    assert _git(released, "rev-parse", "origin/main") == main
    assert "ci_prepush: gate lint\n" in capsys.readouterr().out


@pytest.mark.feature("prepush-gate-lint")
def test_a_run_against_an_origin_without_main_fetches_dev_alone(
    released: Path, tmp_path: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    origin = tmp_path / "origin.git"
    _git(released, "update-ref", "-d", "refs/remotes/origin/main")
    _git(released, "clone", "-q", "--bare", str(released), str(origin))
    _git(released, "remote", "add", "origin", str(origin))
    dev = _git(released, "rev-parse", "dev")
    _commit(released, {"scripts/alpha.py": "A = 2\n"}, "change")

    assert ci_prepush.run(released, ci_prepush.BASE, _Runner()) == 0

    assert _git(released, "rev-parse", "origin/dev") == dev
    out, err = capfd.readouterr()
    assert "ci_prepush: gate lint skipped; origin/main names no released" in out
    assert err == ""
