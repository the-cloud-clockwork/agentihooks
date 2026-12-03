import argparse
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
from collections.abc import Callable
from pathlib import Path

from scripts.ci_mutation.scope import select_tests

STAMP = "ci_prepush"
BASE = "origin/dev"
WORKERS = "2"
LINTED = ("hooks/", "scripts/", "tests/")
ALLOWLIST = "tests/SIZE_ALLOWLIST.json"
GRADER = "scripts/size_limits.py"
TYPE_GRADER = "scripts/type_gate.py"
FRAGMENTS = "changelog.d"
FRAGMENT_GRADER = "scripts/ci_changelog_fragments.py"


def _git(root: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, check=True).stdout.strip()


def stamp_path(root: Path) -> Path:
    return Path(_git(root, "rev-parse", "--absolute-git-dir")) / STAMP


def passed(root: Path) -> bool:
    try:
        path = stamp_path(root)
        return path.is_file() and path.read_text().strip() == _git(root, "rev-parse", "HEAD")
    except (subprocess.CalledProcessError, OSError):
        return False


def changed(root: Path, base: str) -> list[str]:
    return _git(root, "diff", "--name-only", "--diff-filter=d", f"{base}...HEAD").splitlines()


def tests_for(root: Path, names: list[str]) -> list[str]:
    selected = set()
    for name in names:
        path = Path(name)
        if path.suffix != ".py":
            continue
        if path.parts[0] == "tests" and path.name.startswith("test_"):
            selected.add(name)
        elif path.parts[0] == "tests":
            pattern = "test_*.py" if path.parent == Path("tests") else "**/test_*.py"
            selected.update(found.relative_to(root).as_posix() for found in (root / path.parent).glob(pattern))
        selected.update(select_tests(root, path))
    return sorted(selected, key=lambda name: (Path(name).parent.as_posix(), name))


def _snapshot(root: Path, revision: str, folder: Path, *paths: str) -> Path:
    """Check out the files of a revision under paths, every file when none is named, into folder through a private
    index and return it."""
    index = {**os.environ, "GIT_INDEX_FILE": f"{folder}.index"}
    subprocess.run(["git", "-C", str(root), "read-tree", revision], check=True, env=index)
    names = _git(root, "ls-tree", "-r", "-z", "--name-only", revision, *paths)
    subprocess.run(
        ["git", "-C", str(root), "checkout-index", "-z", "--stdin", f"--prefix={folder}/"],
        input=names,
        text=True,
        check=True,
        env=index,
    )
    return folder


def _comment_step(root: Path, revision: str, grade: Path) -> list[tuple[str, list[str]]]:
    protected = _git(root, "ls-tree", revision, "scripts/no_comments.py")
    if not protected and not (root / "scripts/no_comments.py").is_file():
        return []
    snapshot = _snapshot(root, revision, grade / "comments-base")
    grader = snapshot / "scripts/no_comments.py"
    if not grader.is_file():
        grader = root / "scripts/no_comments.py"
    return [("Python comments", [sys.executable, "-I", str(grader), "--base", str(snapshot), "--head", str(root)])]


def _fragment_branch(root: Path, base: str) -> str:
    """Return the branch a push names its changelog fragment after, as CI names a pull request head.

    That is the remote branch the checked out branch tracks, unless it tracks the ref base names, by its remote tracking
    name or by its name on the remote, otherwise the checked out branch; a detached HEAD names none.
    """
    branch = _git(root, "branch", "--show-current")
    if not branch:
        return ""
    head = f"refs/heads/{branch}"
    upstream = _git(root, "for-each-ref", "--format=%(upstream)", head)
    if not upstream:
        return branch
    tracked = _git(root, "for-each-ref", "--format=%(upstream:remoteref)", head)
    if _git(root, "rev-parse", "--symbolic-full-name", base) in (upstream, tracked):
        return branch
    return tracked.removeprefix("refs/heads/")


def _fragments_base(root: Path, base: str, merge_base: str, branch: str) -> str:
    """Return the revision a push's fragments are graded against: the merge base, or a stacked branch's dependency tip.

    That is the newest origin branch tip HEAD descends from that holds the merge base and is not merged into base,
    other than the branch's own, so the open dependency's fragments count as base; a branch that merged base after its
    dependency squash merged no longer holds that tip over the merge base and keeps the merge base.
    """
    own = f"refs/remotes/origin/{branch}"
    tips = _git(
        root,
        "for-each-ref",
        "--format=%(objectname) %(refname)",
        "--sort=-committerdate",
        "--contains",
        merge_base,
        "--merged",
        "HEAD",
        "--no-merged",
        base,
        "refs/remotes/origin/",
    )
    return next((tip for tip, ref in (line.split(" ", 1) for line in tips.splitlines()) if ref != own), merge_base)


def _fragment_step(root: Path, base: str, revision: str, grade: Path) -> list[tuple[str, list[str]]]:
    """Return the changelog fragment step graded as CI's lint job grades a pull request.

    The checker comes from the base tip, as the lint job runs the dev tip copy, and grades the head against a snapshot
    of the merge base fragments, or of an open dependency's tip for a stacked branch, so fragments the base gained or
    lost since the branch point count as neither added nor changed. A fragments base older than the changelog folder
    leaves the step out with a notice.
    """
    if not _git(root, "ls-tree", base, FRAGMENT_GRADER):
        return []
    branch = _fragment_branch(root, base)
    if not branch:
        print("ci_prepush: changelog fragments skipped; HEAD is on no branch to name the fragment from.")
        return []
    revision = _fragments_base(root, base, revision, branch)
    if not _git(root, "ls-tree", revision, FRAGMENTS):
        print(
            f"ci_prepush: changelog fragments skipped; the fragments base {revision[:12]} holds no {FRAGMENTS} folder "
            "to grade against."
        )
        return []
    grader = grade / "ci_changelog_fragments.py"
    grader.write_text(_git(root, "show", f"{base}:{FRAGMENT_GRADER}") + "\n")
    folder = _snapshot(root, revision, grade / "fragments-base", FRAGMENTS)
    command = [sys.executable, "-I", str(grader), "--base", str(folder), "--head", str(root)]
    return [("changelog fragments", [*command, "--branch", branch])]


def _type_step(root: Path, base: str, revision: str, grade: Path) -> list[tuple[str, list[str]]]:
    """Return the strict type gate step in the CI matched environment, graded as CI grades it.

    The baseline comes from the merge base and the grader from the base tip, falling back to the head's own gate
    when the base tip has none.
    """
    if _git(root, "ls-tree", base, TYPE_GRADER):
        grader = grade / "type_gate.py"
        grader.write_bytes(
            subprocess.run(["git", "-C", str(root), "show", f"{base}:{TYPE_GRADER}"], capture_output=True).stdout
        )
    elif (root / TYPE_GRADER).is_file():
        grader = root / TYPE_GRADER
    else:
        return []
    snapshot = _snapshot(root, revision, grade / "types-base")
    return [
        (
            "strict types",
            [
                sys.executable,
                "-m",
                "scripts.type_env",
                "--grader",
                str(grader),
                "--root",
                str(root),
                "--direct-importers",
                "--base",
                str(snapshot),
                "--head",
                str(root),
            ],
        )
    ]


def _snapshot_sources(root: Path, merge_base: str, grade: Path) -> None:
    """Write each merge base source file the size allowlist names into ``grade``, so the grader can match a moved unit."""
    entries = json.loads((grade / ALLOWLIST).read_text())
    for path in sorted({key.rpartition("::")[0] or key for key in entries}):
        shown = subprocess.run(["git", "-C", str(root), "show", f"{merge_base}:{path}"], capture_output=True, text=True)
        if shown.returncode == 0:
            target = grade / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(shown.stdout)


def _size_step(root: Path, revision: str, grade: Path) -> list[tuple[str, list[str]]]:
    for name in (ALLOWLIST, GRADER):
        if not _git(root, "ls-tree", revision, name):
            print(f"ci_prepush: size limits skipped; the merge base {revision[:12]} holds no {name} to grade against.")
            return []
    for name in (ALLOWLIST, GRADER):
        target = grade / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(_git(root, "show", f"{revision}:{name}") + "\n")
    _snapshot_sources(root, revision, grade)
    return [("size limits", [sys.executable, "-I", str(grade / GRADER), "--base", str(grade), "--head", str(root)])]


def _lint_steps(root: Path) -> list[tuple[str, list[str]]]:
    held = [folder for folder in LINTED if (root / folder).is_dir()]
    if not held:
        print(
            f"ci_prepush: ruff check and ruff format skipped; the repository holds none of {', '.join(LINTED)} to lint."
        )
        return []
    return [
        ("ruff check", [sys.executable, "-m", "ruff", "check", *held]),
        ("ruff format", [sys.executable, "-m", "ruff", "format", "--check", *held]),
    ]


def plan(root: Path, base: str, grade: Path) -> list[tuple[str, list[str]]]:
    merge_base = _git(root, "merge-base", base, "HEAD")
    python = sys.executable
    steps = _lint_steps(root)
    steps.extend(_size_step(root, merge_base, grade))
    steps.extend(_comment_step(root, merge_base, grade))
    steps.extend(_fragment_step(root, base, merge_base, grade))
    steps.extend(_type_step(root, base, merge_base, grade))
    from hooks.context.local_test_guard import local_tests_allowed

    if local_tests_allowed() and (tests := tests_for(root, changed(root, base))):
        steps.append(("tests", [python, "-m", "pytest", "-n", WORKERS, "--dist", "loadgroup", "-q", *tests]))
    return steps


def run(root: Path, base: str, execute: Callable[..., subprocess.CompletedProcess] = subprocess.run) -> int:
    stamp = stamp_path(root)
    stamp.unlink(missing_ok=True)
    if _git(root, "status", "--porcelain", "--untracked-files=no"):
        print("ci_prepush: commit or set aside the tracked changes first; the gates grade HEAD.")
        return 1
    if base == BASE:
        _git(root, "fetch", "--no-tags", "origin", "dev")
    env = {name: value for name, value in os.environ.items() if "REDIS" not in name and name != "GITHUB_EVENT_NAME"}
    failed = []
    with tempfile.TemporaryDirectory() as grade:
        for name, command in plan(root, base, Path(grade)):
            print(f"ci_prepush: {name}")
            sys.stdout.flush()
            if command[1] == "-m" and importlib.util.find_spec(command[2]) is None:
                print(f"ci_prepush: missing gate tool {command[2]}; interpreter: {command[0]}")
                failed.append(name)
            elif execute(command, cwd=root, env=env).returncode != 0:
                failed.append(name)
    if failed:
        print(f"ci_prepush: {', '.join(failed)} failed; fix them, commit and run again before pushing.")
        return 1
    head = _git(root, "rev-parse", "HEAD")
    stamp.write_text(head)
    print(f"ci_prepush: every cheap gate passed on {head[:12]}; push it.")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default=BASE)
    args = parser.parse_args(argv)
    return run(Path(_git(Path.cwd(), "rev-parse", "--show-toplevel")), args.base)
