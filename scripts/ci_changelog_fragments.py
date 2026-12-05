"""Refuse a changelog fragment a pull request adds unless it is named from the branch and opens with a section heading."""

import argparse
import os
import subprocess
from collections.abc import Sequence
from pathlib import Path

FOLDER = "changelog.d"
SECTIONS = ("Added", "Changed", "Deprecated", "Removed", "Fixed", "Security")
ORIGIN = "refs/remotes/origin"


def expected_name(branch: str) -> str:
    """Return the one fragment path a pull request from this branch may add."""
    return f"{FOLDER}/{branch.replace('/', '-')}.md"


def section(line: str) -> str | None:
    """Return the section a heading line names as the release notes read it, or None for an entry line."""
    rest = line.lstrip("#")
    if len(line) - len(rest) not in (2, 3) or not rest[:1].isspace():
        return None
    return rest.strip() or (rest[-1] if len(rest) > 1 else None)


def heading_problems(text: str) -> list[str]:
    """List opening and section faults in physical line order."""
    lines = text.splitlines()
    problems: list[str] = []
    if not lines or not lines[0].startswith("###") or section(lines[0]) is None:
        problems.append("its first line is no section heading, so the release notes file its entries under Changed")
    for line in lines:
        name = section(line)
        if name is not None and name not in SECTIONS:
            problems.append(f"the heading {name} names none of the sections {', '.join(SECTIONS)}")
    return problems


def added(base: Path, head: Path) -> list[str]:
    """List added Markdown fragments relative to the head and in path order."""
    for tree in (base, head):
        if not (tree / FOLDER).is_dir():
            raise ValueError(f"{tree} carries no {FOLDER} folder, so the check graded no fragment")
    files = sorted(
        path.relative_to(head).as_posix()
        for path in (head / FOLDER).rglob("*.md")
        if path.is_file() and path != head / FOLDER / "README.md"
    )
    return [name for name in files if not (base / name).is_file()]


def git(tree: Path, *args: str) -> bytes:
    """Return what one git command prints in the tree, or raise when git refuses it."""
    result = subprocess.run(["git", "-C", str(tree), *args], capture_output=True)
    if result.returncode:
        raise ValueError(f"git {' '.join(args)} failed in {tree}: {result.stderr.decode(errors='replace').strip()}")
    return result.stdout


def tip(head: Path, ref: str, name: str) -> bytes | None:
    """Return the file at this path on the ref's tip, or None when the tip carries no such file."""
    listed = git(head, "ls-tree", "-z", ref, "--", name).split(b"\t")[0].split()
    return git(head, "cat-file", "blob", listed[2].decode()) if listed[1:2] == [b"blob"] else None


def inherited(base: Path, head: Path, names: Sequence[str]) -> set[str]:
    """Return the named fragments the head carries unchanged from the tip of an unmerged origin branch it has merged.

    Only the origin branch a fragment is named for vouches for it, so refs at the branch's own commits never vouch for
    the branch's own fragments. Without git in both trees no fragment is inherited.
    """
    if not names or not (base / ".git").exists() or not (head / ".git").exists():
        return set()
    revision = git(base, "rev-parse", "HEAD").decode().strip()
    merged = git(head, "for-each-ref", "--merged", "HEAD", "--no-merged", revision, "--format=%(refname)", ORIGIN)
    tips: dict[str, list[str]] = {}
    for ref in merged.decode().split():
        tips.setdefault(expected_name(ref.removeprefix(f"{ORIGIN}/")), []).append(ref)
    return {
        name for name in names if any(tip(head, ref, name) == (head / name).read_bytes() for ref in tips.get(name, []))
    }


def grade(base: Path, head: Path, branch: str, required: bool) -> tuple[list[str], list[str]]:
    """Return added fragments and problems for naming, new or changed headings, and missing requirements.

    A fragment inherited unchanged from an unmerged dependency branch is neither added nor graded.
    """
    if not branch:
        raise ValueError("no branch name was given, so the check cannot name the fragment a pull request adds")
    expected = expected_name(branch)
    fragments = added(base, head)
    carried = inherited(base, head, [name for name in fragments if name != expected])
    fragments = [name for name in fragments if name not in carried]
    problems: list[str] = []
    for path in sorted((head / FOLDER).rglob("*.md"), key=Path.as_posix):
        if not path.is_file() or path == head / FOLDER / "README.md":
            continue
        name = path.relative_to(head).as_posix()
        if name in carried or (name not in fragments and path.read_bytes() == (base / name).read_bytes()):
            continue
        if name in fragments and name != expected:
            problems.append(f"{name}: a pull request from the branch {branch} adds its fragment as {expected}")
        problems += [f"{name}: {problem}" for problem in heading_problems((head / name).read_text())]
    if required and expected not in fragments:
        problems.append(f"{expected}: a pull request from the branch {branch} adds no fragment at this path")
    return fragments, problems


def main(argv: Sequence[str] | None = None) -> int:
    """Grade the fragments the head adds against the base and report each refusal."""
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", type=Path, required=True)
    parser.add_argument("--head", type=Path, required=True)
    parser.add_argument("--branch", required=True)
    args = parser.parse_args(argv)
    try:
        fragments, problems = grade(
            args.base, args.head, args.branch, os.environ.get("GITHUB_EVENT_NAME") == "pull_request"
        )
    except ValueError as exc:
        print(f"::error::{exc}")
        return 1
    print(f"Changelog fragments: {len(fragments)} added, {len(problems)} problems")
    for problem in problems:
        print(f"::error::{problem}")
    return int(bool(problems))


if __name__ == "__main__":
    raise SystemExit(main())
