import os
import subprocess
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[3]


@pytest.mark.parametrize(
    "same_tree,expected",
    [(True, "next=2.17.0\nexisting=true\n"), (False, "next=2.17.1\nexisting=false\n")],
)
def test_a_rerun_reuses_the_existing_tree_tag_and_a_new_tree_gets_one_patch(tmp_path, same_tree, expected):
    tools = tmp_path / "bin"
    tools.mkdir()
    git = tools / "git"
    git.write_text(
        "#!/usr/bin/env bash\nset -euo pipefail\n"
        'case "$1" in\n'
        '  tag) printf "v2.17.0\\nv2.16.0\\n" ;;\n'
        "  rev-parse)\n"
        '    if [[ "$2" == HEAD* ]]; then echo current; else echo "$TAG_TREE"; fi ;;\n'
        "  *) exit 1 ;;\n"
        "esac\n"
    )
    git.chmod(0o755)
    output = tmp_path / "output"
    result = subprocess.run(
        ["bash", str(ROOT / "scripts/ci_release.sh"), "version"],
        env={
            **os.environ,
            "PATH": f"{tools}:{os.environ['PATH']}",
            "GITHUB_OUTPUT": str(output),
            "TAG_TREE": "current" if same_tree else "previous",
            "REUSE_TREE": "true",
            "BUMP": "patch",
        },
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    assert output.read_text().endswith(expected)


_GIT_ENV = {
    "GIT_AUTHOR_NAME": "t",
    "GIT_AUTHOR_EMAIL": "t@t",
    "GIT_COMMITTER_NAME": "t",
    "GIT_COMMITTER_EMAIL": "t@t",
    "GIT_CONFIG_GLOBAL": os.devnull,
    "GIT_CONFIG_NOSYSTEM": "1",
}


def _git(repo, *args):
    subprocess.run(["git", *args], cwd=repo, check=True, env={**os.environ, **_GIT_ENV})


def _commit(repo, files, message):
    for name, text in files.items():
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        (repo / name).write_text(text)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-qm", message)


def _notes(repo, next_version):
    out = repo.parent / f"notes-{next_version}.md"
    result = subprocess.run(
        ["bash", str(ROOT / "scripts/ci_release.sh"), "notes", "HEAD", next_version, str(out)],
        cwd=repo,
        env={**os.environ, **_GIT_ENV},
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    return out.read_text()


def test_release_notes_assemble_every_fragment_added_since_the_previous_tag(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _commit(repo, {"changelog.d/old.md": "### Fixed\n\n- released before\n"}, "old")
    assert _notes(repo, "1.0.0") == "## Changelog\n\n### Fixed\n\n- released before\n\n"
    _git(repo, "tag", "v1.0.0")
    _commit(
        repo,
        {
            "changelog.d/old.md": "### Fixed\n\n- released before, typo fixed\n",
            "changelog.d/README.md": "# Changelog fragments\n\n- not an entry\n",
            "changelog.d/branch-a.md": "### Added\n\n- alpha feature\n#123 wrapped line\n\n### Fixed\n\n- alpha fix\n",
            "changelog.d/branch-b.md": "### Added\n\n- beta feature\n",
        },
        "parallel entries",
    )
    _git(repo, "tag", "v1.0.1")

    assert _notes(repo, "1.0.1") == (
        "## Changelog\n\n"
        "### Added\n\n- alpha feature\n#123 wrapped line\n- beta feature\n\n"
        "### Fixed\n\n- alpha fix\n\n"
    )
    assert _notes(repo, "1.0.2") == ""


@pytest.mark.feature("release-notes-fit-github-limit")
@pytest.mark.parametrize("graded", ["dev", "absent"])
def test_notes_over_the_github_limit_keep_the_newest_entries_whole_and_count_the_rest(
    tmp_path: Path, graded: str
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _commit(repo, {"changelog.d/old.md": "### Fixed\n\n- released before\n"}, "old")
    _git(repo, "tag", "v1.0.0")
    _git(repo, "branch", "released")
    headings = {"b-oldest": "Changed", "c-middle": "Added", "z-newest": "Fixed"}
    entries = {name: f"- {name} {name[0] * 50_000}\nwrapped end of {name}\n" for name in headings}
    for name, heading in headings.items():
        _commit(repo, {f"changelog.d/{name}.md": f"### {heading}\n\n- small {name}\n{entries[name]}"}, name)
    dev = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=repo, text=True).strip()
    _git(repo, "checkout", "-q", "released")
    _git(repo, "read-tree", "-u", "--reset", dev)
    _git(repo, "commit", "-qm", f"Promote\n\nGraded dev revision: {dev if graded == 'dev' else 'f' * 40}")

    notes = _notes(repo, "1.0.1")

    dropped = "c-middle" if graded == "dev" else "z-newest"
    body = "".join(
        f"### {headings[name]}\n\n- small {name}\n{'' if name == dropped else entries[name]}\n"
        for name in ("c-middle", "b-oldest", "z-newest")
    )
    assert len(notes) <= 120_000
    assert notes == (
        f"## Changelog\n\n{body}"
        "1 older entry was left out to fit the size GitHub accepts; "
        "[every entry of this release](https://github.com/the-cloud-clockwork/agentihooks/compare/v1.0.0...v1.0.1)"
        " stands in the changelog.d folder.\n"
    )


@pytest.mark.feature("release-notes-fit-github-limit")
def test_six_hundred_fragments_fit_the_github_limit_and_account_for_every_entry(tmp_path: Path) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q")
    _commit(repo, {"changelog.d/old.md": "### Fixed\n\n- released before\n"}, "old")
    _git(repo, "tag", "v1.0.0")
    files = {f"changelog.d/f-{number:03}.md": f"### Fixed\n\n- entry {'x' * 300}\n" for number in range(600)}
    _commit(repo, files, "six hundred")

    notes = _notes(repo, "1.0.1")

    kept = notes.count("- entry ")
    assert 0 < kept < 600
    assert len(notes) <= 120_000
    assert f"\n{600 - kept} older entries were left out " in notes


@pytest.mark.feature("release-notes-fit-github-limit")
@pytest.mark.parametrize(
    "fault", ["", "125_000|900_000", "{left} older|some older", "BODY_LIMIT - GENERATED_ROOM|5_000"]
)
def test_the_registered_check_fails_once_large_notes_are_not_cut_or_do_not_count_the_rest(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    from scripts.feature_checks import release_notes_cut
    from scripts.swarm import fresh_proof

    old, _, new = fault.partition("|")
    scripts = tmp_path / "scripts"
    scripts.mkdir()
    (scripts / "__init__.py").touch()
    for name in ("ci_release.sh", "ci_release_notes.py"):
        source = (ROOT / "scripts" / name).read_text()
        (scripts / name).write_text(source.replace(old, new) if fault else source)
    monkeypatch.setattr(release_notes_cut, "SCRIPT", scripts / "ci_release.sh")

    assert fresh_proof.CHECKS["release-notes-cut"]() is not bool(fault)


@pytest.mark.feature("promotion-names-unpublished-tag")
@pytest.mark.parametrize(
    ("releases", "warning"),
    [
        ("v1.0.2\nv1.0.0\n", "::warning title=Tag without a release::v1.0.1 of main has no GitHub release\n"),
        ("v1.0.2\nv1.0.1\nv1.0.0\n", ""),
        (None, "::warning title=Tag without a release::the GitHub releases could not be read\n"),
        ("no tags", "::warning title=Tag without a release::the tags of main could not be read\n"),
    ],
    ids=["unpublished", "all-published", "unreadable", "unreadable-tags"],
)
def test_the_release_step_warns_about_an_earlier_tag_of_main_without_a_release(
    tmp_path: Path, releases: str | None, warning: str
) -> None:
    steps = yaml.safe_load((ROOT / ".github/workflows/promote.yml").read_text())["jobs"]["promote"]["steps"]
    step = next(step for step in steps if step.get("name") == "Create the release with generated notes")
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    for tag in ("v1.0.0", "v1.0.1", "v1.0.2-rc1", "v1.0.3"):
        _commit(repo, {"file": tag}, tag)
        _git(repo, "tag", tag)
    _git(repo, "checkout", "-q", "-b", "side", "v1.0.0")
    _commit(repo, {"file": "side"}, "side")
    _git(repo, "tag", "v0.9.9")
    _git(repo, "checkout", "-q", "main")
    (repo / "scripts").symlink_to(ROOT / "scripts")
    tools = tmp_path / "bin"
    tools.mkdir()
    listed = tmp_path / "releases"
    if releases is not None:
        listed.write_text(releases)
    gh = tools / "gh"
    gh.write_text(
        "#!/bin/bash\nset -euo pipefail\n"
        'case "$1 $2" in\n'
        '  "release list") cat "$RELEASES" ;;\n'
        '  "release view") exit 1 ;;\n'
        '  "release create") echo "created $3" >> "$CALLS" ;;\n'
        "esac\n"
    )
    gh.chmod(0o755)
    if releases == "no tags":
        git = tools / "git"
        git.write_text('#!/bin/bash\n[[ "$1 $2" != "tag --merged" ]] || exit 1\nPATH="${PATH#*:}"\nexec git "$@"\n')
        git.chmod(0o755)
    calls = tmp_path / "calls"
    result = subprocess.run(
        ["/bin/bash", "-eo", "pipefail", "-c", step["run"]],
        cwd=repo,
        env={
            **os.environ,
            **_GIT_ENV,
            "PATH": f"{tools}:{os.environ['PATH']}",
            "RELEASES": str(listed),
            "CALLS": str(calls),
            "RUNNER_TEMP": str(tmp_path),
            "GITHUB_REPOSITORY": "the-cloud-clockwork/agentihooks",
            "RELEASE_SHA": "main",
            "NEXT": "1.0.3",
        },
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
    assert result.stdout == warning
    assert calls.read_text() == "created v1.0.3\n"


@pytest.mark.feature("promotion-writes-recover-server-errors")
@pytest.mark.parametrize(
    "scenario,passed,posts",
    [
        ("retry", True, 2),
        ("landed", True, 1),
        ("existing", True, 1),
        ("wrong", False, 1),
        ("forbidden", False, 1),
        ("missing", False, 1),
        ("exhausted", False, 4),
    ],
)
def test_verified_tag_publication_uses_app_rest_when_git_is_refused(
    tmp_path: Path, scenario: str, passed: bool, posts: int
) -> None:
    step = next(
        step
        for step in yaml.safe_load((ROOT / ".github/workflows/promote.yml").read_text())["jobs"]["promote"]["steps"]
        if step.get("name") == "Tag and verify the promoted package"
    )
    assert step["env"]["GH_TOKEN"] == "${{ steps.app-token.outputs.token }}"
    tools = tmp_path / "bin"
    tools.mkdir()
    calls = tmp_path / "calls"
    for name, body in {
        "git": 'echo "git refused" >> "$CALLS"; exit 128\n',
        "bash": (
            'echo "bash $*" >> "$CALLS"\n'
            'if [[ "${2:-}" == remote-tag ]]; then exec /bin/bash "$RELEASE_SCRIPT" "${@:2}"; fi\n'
        ),
        "sleep": 'echo "sleep $*" >> "$CALLS"\n',
        "gh": r"""[[ "$GH_TOKEN" == fixture-app ]]
echo "gh $*" >> "$CALLS"
if [[ " $* " == *" POST "* ]]; then
  count=0
  if [[ -f "$COUNTER" ]]; then read -r count < "$COUNTER"; fi
  count=$((count + 1))
  echo "$count" > "$COUNTER"
  if [[ "$SCENARIO" == retry && "$count" -gt 1 ]]; then exit 0; fi
  status=502
  if [[ "$SCENARIO" == existing || "$SCENARIO" == missing ]]; then status=422; fi
  if [[ "$SCENARIO" == forbidden ]]; then status=403; fi
  echo "gh: Server Error (HTTP $status)" >&2
  exit 1
fi
if [[ " $* " == *"git/ref/tags/v2.17.1"* ]]; then
  case "$SCENARIO" in
    landed|existing) echo release-commit; exit 0 ;;
    wrong) echo other-commit; exit 0 ;;
  esac
  echo 'gh: Not Found (HTTP 404)' >&2
  exit 1
fi
echo 'Unexpected GitHub request' >&2
exit 2
""",
    }.items():
        tool = tools / name
        tool.write_text("#!/bin/bash\nset -euo pipefail\n" + body)
        tool.chmod(0o755)
    result = subprocess.run(
        ["/bin/bash", "-euo", "pipefail", "-c", step["run"]],
        cwd=ROOT,
        env={
            **os.environ,
            "PATH": f"{tools}:{os.environ['PATH']}",
            "CALLS": str(calls),
            "COUNTER": str(tmp_path / "counter"),
            "RELEASE_SCRIPT": str(ROOT / "scripts/ci_release.sh"),
            "SCENARIO": scenario,
            "GH_TOKEN": "fixture-app",
            "GITHUB_REPOSITORY": "the-cloud-clockwork/agentihooks",
            "RELEASE_SHA": "release-commit",
            "NEXT": "2.17.1",
        },
        capture_output=True,
        text=True,
    )
    assert (result.returncode == 0) is passed, result.stdout + result.stderr
    recorded = calls.read_text().splitlines()
    assert recorded[:2] == [
        "bash scripts/ci_release.sh tag release-commit 2.17.1",
        "bash scripts/ci_release.sh verify release-commit 2.17.1",
    ]
    assert "git refused" not in recorded
    assert sum(line.startswith("gh ") and " POST " in line for line in recorded) == posts
    sleeps = [line for line in recorded if line.startswith("sleep ")]
    assert len(sleeps) == (posts - 1)
    if scenario in {"landed", "existing", "wrong"}:
        assert any("git/ref/tags/v2.17.1" in line for line in recorded)
