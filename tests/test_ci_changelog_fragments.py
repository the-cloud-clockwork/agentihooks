import json
import os
import re
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml

from scripts.ci_changelog_fragments import SECTIONS, expected_name, grade, heading_problems, main, section
from tests.contracts.ci_tiers.test_workflow import enabled, jobs_for

ROOT = Path(__file__).resolve().parents[1]
RED_FIXTURE = ROOT / "tests/fixtures/ci_changelog_fragments/red.md"
CLEAN_FIXTURE = ROOT / "tests/fixtures/ci_changelog_fragments/clean.md"
UNHEADED = "its first line is no section heading, so the release notes file its entries under Changed"
UNKNOWN = "the heading Fixes names none of the sections Added, Changed, Deprecated, Removed, Fixed, Security"
STEP = "Refuse changelog fragments named off the branch or opening without a section heading"


def _tree(root: Path, files: dict[str, str]) -> Path:
    for name, text in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return root


def _trees(tmp_path: Path, added: dict[str, str]) -> tuple[str, str]:
    merged = {"changelog.d/README.md": "# Changelog fragments\n", "changelog.d/old.md": "- Merged unheaded.\n"}
    return str(_tree(tmp_path / "base", merged)), str(_tree(tmp_path / "head", merged | added))


def test_the_red_fixture_reports_the_unheaded_start_and_the_unknown_section_in_line_order() -> None:
    assert heading_problems(RED_FIXTURE.read_text()) == [UNHEADED, UNKNOWN]


def test_the_clean_fixture_reports_nothing() -> None:
    assert heading_problems(CLEAN_FIXTURE.read_text()) == []


@pytest.mark.parametrize("text", ["", "\n  \n"])
def test_a_fragment_without_a_written_line_has_no_section_heading(text: str) -> None:
    assert heading_problems(text) == [UNHEADED]


def test_a_section_heading_with_trailing_spaces_names_its_section() -> None:
    assert heading_problems("### Fixed  \n\n- An entry.\n") == []


def test_the_branch_names_the_fragment_with_every_slash_as_a_dash() -> None:
    assert expected_name("team/eng/1") == "changelog.d/team-eng-1.md"


def test_fragments_named_off_the_branch_or_opening_without_a_heading_are_red(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    base, head = _trees(
        tmp_path,
        {
            "changelog.d/12311.fixed.md": "- Ships under Changed.\n",
            "changelog.d/eng-1.md": CLEAN_FIXTURE.read_text(),
            "changelog.d/notes/eng-1.md": RED_FIXTURE.read_text(),
        },
    )
    assert main(["--base", base, "--head", head, "--branch", "eng-1"]) == 1
    assert capsys.readouterr().out.splitlines() == [
        "Changelog fragments: 3 added, 5 problems",
        "::error::changelog.d/12311.fixed.md: a pull request from the branch eng-1 adds its fragment as "
        "changelog.d/eng-1.md",
        f"::error::changelog.d/12311.fixed.md: {UNHEADED}",
        "::error::changelog.d/notes/eng-1.md: a pull request from the branch eng-1 adds its fragment as "
        "changelog.d/eng-1.md",
        f"::error::changelog.d/notes/eng-1.md: {UNHEADED}",
        f"::error::changelog.d/notes/eng-1.md: {UNKNOWN}",
    ]


def test_the_fragment_named_from_the_branch_under_section_headings_is_green(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    base, head = _trees(tmp_path, {"changelog.d/team-eng-1.md": CLEAN_FIXTURE.read_text()})
    assert main(["--base", base, "--head", head, "--branch", "team/eng-1"]) == 0
    assert capsys.readouterr().out.splitlines() == ["Changelog fragments: 1 added, 0 problems"]


def test_an_empty_branch_name_grades_nothing_and_is_red(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    base, head = _trees(tmp_path, {"changelog.d/eng-1.md": CLEAN_FIXTURE.read_text()})
    assert main(["--base", base, "--head", head, "--branch", ""]) == 1
    assert capsys.readouterr().out.splitlines() == [
        "::error::no branch name was given, so the check cannot name the fragment a pull request adds"
    ]


@pytest.mark.parametrize("side", ["--base", "--head"])
def test_a_tree_without_the_changelog_folder_grades_nothing_and_is_red(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], side: str
) -> None:
    base, head = _trees(tmp_path, {"changelog.d/eng-1.md": CLEAN_FIXTURE.read_text()})
    trees = {"--base": base, "--head": head} | {side: str(tmp_path / "elsewhere")}
    assert main([*(word for flag, path in trees.items() for word in (flag, path)), "--branch", "eng-1"]) == 1
    assert capsys.readouterr().out.splitlines() == [
        f"::error::{tmp_path / 'elsewhere'} carries no changelog.d folder, so the check graded no fragment"
    ]


def test_a_fragment_that_is_not_utf8_is_red_with_its_decode_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    base, head = _trees(tmp_path, {})
    (Path(head) / "changelog.d/eng-1.md").write_bytes(b"### Fixed\n\n- \xff\n")
    assert main(["--base", base, "--head", head, "--branch", "eng-1"]) == 1
    assert capsys.readouterr().out.splitlines() == [
        "::error::'utf-8' codec can't decode byte 0xff in position 13: invalid start byte"
    ]


@pytest.mark.parametrize("dropped", ["--base", "--head", "--branch"])
def test_each_argument_is_required(dropped: str) -> None:
    given = {"--base": "base", "--head": "head", "--branch": "eng-1"}
    with pytest.raises(SystemExit) as exit_info:
        main([word for flag, value in given.items() if flag != dropped for word in (flag, value)])
    assert exit_info.value.code == 2


@pytest.mark.parametrize(
    "line",
    [
        "### Added",
        "## Fixed",
        "###\tChanged",
        "### Fixed  ",
        "###   Security",
        "#### Fixed",
        "# Fixed",
        "###Fixed",
        "  ### Fixed",
        "##X Fixed",
        "##",
        "### ",
        "###  ",
        "##\t ",
        "##\t\t ",
        "- An entry.",
    ],
)
def test_a_line_reads_as_the_heading_the_release_notes_read(line: str) -> None:
    found = re.search(r're\.fullmatch\(r"([^"]+)", line\)', (ROOT / "scripts/ci_release.sh").read_text())
    assert found
    match = re.fullmatch(found.group(1), line)
    assert section(line) == (match.group(1) if match else None)


def test_the_sections_are_the_ones_the_release_notes_order() -> None:
    notes = (ROOT / "scripts/ci_release.sh").read_text()
    assert f"order = {json.dumps(list(SECTIONS))}" in notes


@pytest.mark.feature("pr-changelog-fragment-admission-first")
def test_selection_grades_the_pull_request_branch_with_the_protected_grader() -> None:
    steps = yaml.safe_load((ROOT / ".github/workflows/test.yml").read_text())["jobs"]["select"]["steps"]
    names = [step.get("name") for step in steps]
    step = steps[names.index(STEP)]
    assert names.index("Check out the admission base") < names.index(STEP) < names.index("Lint before shard admission")
    assert step["if"] == "github.event_name == 'pull_request'"
    assert step["env"] == {"BRANCH": "${{ github.head_ref || github.ref_name }}"}
    assert step["run"] == (
        'cd "$RUNNER_TEMP/grader"\n'
        "python -m scripts.ci_changelog_fragments"
        ' --base "$RUNNER_TEMP/base" --head "$GITHUB_WORKSPACE" --branch "$BRANCH"\n'
    )


@pytest.mark.feature("pr-changelog-fragment-admission-first")
def test_every_pull_request_run_grades_the_fragments_once_with_the_protected_grader() -> None:
    jobs = yaml.safe_load((ROOT / ".github/workflows/test.yml").read_text())["jobs"]
    graded = [
        (job_id, step)
        for job_id, job in jobs.items()
        for step in job.get("steps", [])
        if "scripts.ci_changelog_fragments" in step.get("run", "")
    ]
    assert [step["name"] for _, step in graded] == [STEP]
    job_id, step = graded[0]
    later = jobs[job_id]["steps"][jobs[job_id]["steps"].index(step) + 1 :]
    assert job_id in jobs_for("pull_request") & jobs_for("pull_request", scope="selected")
    assert enabled(step["if"], "pull_request", {})
    assert step["env"] == {"BRANCH": "${{ github.head_ref || github.ref_name }}"}
    assert step["run"].startswith('cd "$RUNNER_TEMP/grader"\n')
    assert f"Cancel remaining pull request jobs after {STEP}" in [other.get("name") for other in later]


def _admitted(jobs: dict[str, Any], leg: str, host: str, result: str, scope: str) -> bool:
    passed = SimpleNamespace(result="success", outputs=SimpleNamespace(scope=scope, sonar="run", authoritative=""))
    failed = SimpleNamespace(result=result, outputs=SimpleNamespace(scope="", sonar="", authoritative=""))
    needs = {name: failed if name == host and result != "success" else passed for name in jobs[leg]["needs"]}
    return enabled(jobs[leg]["if"], "pull_request", needs)


@pytest.mark.feature("pr-changelog-fragment-admission-first")
@pytest.mark.parametrize(
    ("scope", "legs"), [("full", ("split", "unit", "shard-check")), ("selected", ("unit-selected",))]
)
def test_a_failed_fragment_check_admits_no_test_leg(scope: str, legs: tuple[str, ...]) -> None:
    jobs = yaml.safe_load((ROOT / ".github/workflows/test.yml").read_text())["jobs"]
    host = next(job_id for job_id, job in jobs.items() if STEP in [step.get("name") for step in job.get("steps", [])])
    assert all(_admitted(jobs, leg, host, "success", scope) for leg in legs)
    assert not any(_admitted(jobs, leg, host, result, scope) for leg in legs for result in ("failure", "cancelled"))


@pytest.mark.feature("changelog-fragment-required-on-pull-request")
@pytest.mark.parametrize("in_base", [False, True])
def test_a_pull_request_that_adds_no_branch_fragment_is_red_naming_the_path(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, in_base: bool
) -> None:
    monkeypatch.setenv("GITHUB_EVENT_NAME", "pull_request")
    base, head = _trees(tmp_path, {})
    if in_base:
        for tree in (base, head):
            _tree(Path(tree), {"changelog.d/team-eng-1.md": CLEAN_FIXTURE.read_text()})
    assert main(["--base", base, "--head", head, "--branch", "team/eng-1"]) == 1
    assert capsys.readouterr().out.splitlines() == [
        "Changelog fragments: 0 added, 1 problems",
        "::error::changelog.d/team-eng-1.md: a pull request from the branch team/eng-1 adds no fragment at this path",
    ]


@pytest.mark.feature("changelog-fragment-required-on-pull-request")
@pytest.mark.parametrize("event", ["workflow_dispatch", "push", "merge_group", None])
def test_a_run_outside_a_pull_request_that_adds_no_fragment_stays_green(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, event: str | None
) -> None:
    if event is None:
        monkeypatch.delenv("GITHUB_EVENT_NAME", raising=False)
    else:
        monkeypatch.setenv("GITHUB_EVENT_NAME", event)
    base, head = _trees(tmp_path, {})
    assert main(["--base", base, "--head", head, "--branch", "team/eng-1"]) == 0
    assert capsys.readouterr().out.splitlines() == ["Changelog fragments: 0 added, 0 problems"]


@pytest.mark.feature("changelog-fragment-required-on-pull-request")
def test_a_pull_request_that_adds_its_branch_fragment_is_green(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GITHUB_EVENT_NAME", "pull_request")
    base, head = _trees(tmp_path, {"changelog.d/team-eng-1.md": CLEAN_FIXTURE.read_text()})
    assert main(["--base", base, "--head", head, "--branch", "team/eng-1"]) == 0
    assert capsys.readouterr().out.splitlines() == ["Changelog fragments: 1 added, 0 problems"]


@pytest.mark.feature("changelog-fragment-required-on-pull-request")
def test_a_pull_request_that_adds_only_a_misnamed_fragment_is_red_naming_both(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GITHUB_EVENT_NAME", "pull_request")
    base, head = _trees(tmp_path, {"changelog.d/notes.md": CLEAN_FIXTURE.read_text()})
    assert main(["--base", base, "--head", head, "--branch", "team/eng-1"]) == 1
    assert capsys.readouterr().out.splitlines() == [
        "Changelog fragments: 1 added, 2 problems",
        "::error::changelog.d/notes.md: a pull request from the branch team/eng-1 adds its fragment as "
        "changelog.d/team-eng-1.md",
        "::error::changelog.d/team-eng-1.md: a pull request from the branch team/eng-1 adds no fragment at this path",
    ]


@pytest.mark.feature("changelog-fragment-opening-heading")
@pytest.mark.parametrize("changed", [False, True])
@pytest.mark.parametrize(
    "opening",
    ["### Added", "### Changed", "### Deprecated", "### Removed", "### Fixed", "### Security", "###\tFixed  "],
)
def test_selected_fragments_accept_allowed_first_lines(tmp_path: Path, changed: bool, opening: str) -> None:
    base, head = _trees(tmp_path, {})
    name = "changelog.d/old.md" if changed else "changelog.d/eng-1.md"
    _tree(Path(head), {name: f"{opening}\n\n- An entry.\n\n## Changed\n\n- Later entry.\n"})
    assert grade(Path(base), Path(head), "eng-1", not changed) == ([] if changed else [name], [])


@pytest.mark.feature("changelog-fragment-opening-heading")
@pytest.mark.parametrize("changed", [False, True])
@pytest.mark.parametrize(
    "text",
    [
        "- Prose first.\n\n### Fixed\n\n- Later entry.\n",
        "\n### Fixed\n\n- An entry.\n",
        " \t\n### Fixed\n\n- An entry.\n",
        "",
        "## Fixed\n\n- An entry.\n",
        "# Fixed\n\n- An entry.\n",
        "#### Fixed\n\n- An entry.\n",
        "###Fixed\n\n- An entry.\n",
        " ### Fixed\n\n- An entry.\n",
        "### fixed\n\n- An entry.\n",
        "### Unknown\n\n- An entry.\n",
        "### Fixed\n\n### Unknown\n\n- An entry.\n",
    ],
)
def test_selected_fragments_reject_invalid_headings(tmp_path: Path, changed: bool, text: str) -> None:
    base, head = _trees(tmp_path, {})
    name = "changelog.d/old.md" if changed else "changelog.d/eng-1.md"
    _tree(Path(head), {name: text})
    fragments, problems = grade(Path(base), Path(head), "eng-1", not changed)
    assert fragments == ([] if changed else [name])
    assert problems
    assert all(problem.startswith(f"{name}: ") for problem in problems)


@pytest.mark.feature("changelog-fragment-opening-heading")
@pytest.mark.parametrize("in_base", [False, True])
@pytest.mark.parametrize("name", ["changelog.d/README.md", "changelog.d/notes.txt"])
def test_only_changed_markdown_fragments_are_graded(tmp_path: Path, in_base: bool, name: str) -> None:
    base, head = _trees(tmp_path, {})
    if in_base:
        _tree(Path(base), {name: "Previous nonfragment.\n"})
    else:
        (Path(base) / name).unlink(missing_ok=True)
    _tree(Path(head), {name: "Changed nonfragment.\n"})
    _tree(Path(base), {"changelog.d/removed.md": "- Removed prose.\n"})
    (Path(head) / "changelog.d/not-a-fragment.md").mkdir()
    for tree in (base, head):
        (Path(tree) / "changelog.d/unchanged.md").write_bytes(b"- Legacy prose.\xff\n")
    assert grade(Path(base), Path(head), "eng-1", False) == ([], [])


@pytest.mark.feature("changelog-fragment-opening-heading")
@pytest.mark.parametrize("changed", [False, True])
@pytest.mark.parametrize("valid", [False, True])
def test_command_accepts_valid_content_and_names_planted_prose(tmp_path: Path, changed: bool, valid: bool) -> None:
    base, head = _trees(tmp_path, {"changelog.d/eng-1.md": "### Fixed\n\n- Branch entry.\n"})
    name = "changelog.d/old.md" if changed else "changelog.d/eng-1.md"
    text = "### Fixed\n\n- Valid entry.\n" if valid else "- Planted prose.\n\n### Fixed\n\n- Later entry.\n"
    _tree(Path(head), {name: text})
    command = [
        sys.executable,
        "-m",
        "scripts.ci_changelog_fragments",
        "--base",
        base,
        "--head",
        head,
        "--branch",
        "eng-1",
    ]
    result = subprocess.run(
        command,
        cwd=ROOT,
        env=dict(os.environ, GITHUB_EVENT_NAME="pull_request"),
        capture_output=True,
        text=True,
        check=False,
    )
    if report_dir := os.environ.get("PROOF_REPORT_DIR"):
        report = Path(report_dir) / f"changelog-{'changed' if changed else 'new'}-{'valid' if valid else 'prose'}.json"
        report.parent.mkdir(parents=True, exist_ok=True)
        report.write_text(
            json.dumps(
                {
                    "checker_revision": os.environ.get("GITHUB_SHA"),
                    "command": command,
                    "fragment": name,
                    "content": text,
                    "returncode": result.returncode,
                    "stdout": result.stdout,
                    "stderr": result.stderr,
                },
                indent=2,
            )
        )
    assert result.stderr == ""
    assert result.returncode == (0 if valid else 1)
    if valid:
        assert result.stdout.splitlines() == ["Changelog fragments: 1 added, 0 problems"]
    else:
        assert f"::error::{name}: " in result.stdout


@pytest.mark.feature("changelog-fragment-opening-heading")
def test_diagnostic_order_follows_relative_filenames(tmp_path: Path) -> None:
    base, head = _trees(
        tmp_path,
        {
            "changelog.d/a.md": "- Prose.\n",
            "changelog.d/a/entry.md": "- Prose.\n",
        },
    )
    assert grade(Path(base), Path(head), "eng-1", False) == (
        ["changelog.d/a.md", "changelog.d/a/entry.md"],
        [
            "changelog.d/a.md: a pull request from the branch eng-1 adds its fragment as changelog.d/eng-1.md",
            f"changelog.d/a.md: {UNHEADED}",
            "changelog.d/a/entry.md: a pull request from the branch eng-1 adds its fragment as changelog.d/eng-1.md",
            f"changelog.d/a/entry.md: {UNHEADED}",
        ],
    )


@pytest.mark.feature("changelog-fragment-opening-heading")
@pytest.mark.parametrize("valid", [False, True])
def test_a_fragment_replacing_a_directory_is_added(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], valid: bool
) -> None:
    monkeypatch.setenv("GITHUB_EVENT_NAME", "pull_request")
    base, head = _trees(tmp_path, {})
    name = "changelog.d/eng-1.md"
    _tree(Path(base), {f"{name}/child.md": "### Fixed\n\n- Prior nested fragment.\n"})
    _tree(Path(head), {name: "### Fixed\n\n- Valid fragment.\n" if valid else "- Planted prose.\n"})
    problems = [] if valid else [f"{name}: {UNHEADED}"]
    assert grade(Path(base), Path(head), "eng-1", True) == ([name], problems)
    assert main(["--base", base, "--head", head, "--branch", "eng-1"]) == (0 if valid else 1)
    assert capsys.readouterr().out.splitlines() == [
        f"Changelog fragments: 1 added, {len(problems)} problems",
        *(f"::error::{problem}" for problem in problems),
    ]


@pytest.mark.feature("changelog-fragment-opening-heading")
def test_unchanged_fragments_do_not_end_the_scan(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("GITHUB_EVENT_NAME", "pull_request")
    name = "changelog.d/z.md"
    base, head = _trees(tmp_path, {name: "- Planted prose after unchanged old.md.\n"})
    assert grade(Path(base), Path(head), "z", True) == ([name], [f"{name}: {UNHEADED}"])
    assert main(["--base", base, "--head", head, "--branch", "z"]) == 1
    assert capsys.readouterr().out.splitlines() == [
        "Changelog fragments: 1 added, 1 problems",
        f"::error::{name}: {UNHEADED}",
    ]


@pytest.mark.feature("changelog-fragment-opening-heading")
@pytest.mark.parametrize("changed", [False, True])
@pytest.mark.parametrize("valid", [False, True])
def test_nested_readme_is_a_fragment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], changed: bool, valid: bool
) -> None:
    monkeypatch.setenv("GITHUB_EVENT_NAME", "pull_request")
    branch = "changelog.d/eng-1.md"
    nested = "changelog.d/notes/README.md"
    base, head = _trees(tmp_path, {branch: "### Fixed\n\n- Branch fragment.\n"})
    if changed:
        _tree(Path(base), {nested: "### Added\n\n- Historical nested fragment.\n"})
    _tree(Path(head), {nested: "### Fixed\n\n- Valid nested entry.\n" if valid else "- Planted nested prose.\n"})
    fragments = [branch] if changed else [branch, nested]
    problems = [] if changed else [f"{nested}: a pull request from the branch eng-1 adds its fragment as {branch}"]
    if not valid:
        problems.append(f"{nested}: {UNHEADED}")
    assert grade(Path(base), Path(head), "eng-1", True) == (fragments, problems)
    assert main(["--base", base, "--head", head, "--branch", "eng-1"]) == int(bool(problems))
    assert capsys.readouterr().out.splitlines() == [
        f"Changelog fragments: {len(fragments)} added, {len(problems)} problems",
        *(f"::error::{problem}" for problem in problems),
    ]
