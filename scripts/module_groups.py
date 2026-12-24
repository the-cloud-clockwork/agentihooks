"""The module groups page read against the coordination modules it lists.

The page's own test and the check before a push call the same functions. As a command it refuses a push that leaves the
page with a fault the merge base does not have."""

import argparse
import re
import subprocess
from collections import Counter
from collections.abc import Iterable
from pathlib import Path

PAGE = "docs/reference/module-groups.md"
FOLDERS = ("swarm", "swarm_v2", "swarm_ledger", "hive", "hub", "events", "inbox", "gates", "tick")
MARKS = {"works", "fails", "unknown"}
MEMBERS = re.compile(r"- `(?P<folder>scripts/[\w/]+)`: (?P<names>`\w+`(?:, `\w+`)*)")
COMMIT = re.compile(r"\[`[0-9a-f]{9}`\]\(https://github\.com/the-cloud-clockwork/agentihooks/commit/[0-9a-f]{40}\)")


def section(page: str, title: str) -> list[str]:
    """Return the lines under a level two heading, up to the next one."""
    return page.partition(f"\n## {title}\n")[2].partition("\n## ")[0].splitlines()


def rows(page: str, title: str) -> list[list[str]]:
    """Return the cells of each body row of the table under a level two heading."""
    lines = [line for line in section(page, title) if line.startswith("|")]
    return [[cell.strip() for cell in line.strip("|").split("|")] for line in lines[2:]]


def coordination(paths: Iterable[str]) -> set[str]:
    """Return the paths, below the repository root, that are Python modules of the coordination folders."""
    folders = tuple(f"scripts/{folder}/" for folder in FOLDERS)
    return {path for path in paths if path.startswith(folders) and path.endswith(".py")}


def modules(root: Path) -> set[str]:
    """Return every Python module of the coordination folders as a path below the repository root."""
    return coordination(path.relative_to(root).as_posix() for path in (root / "scripts").rglob("*.py"))


def members(page: str) -> dict[str, list[str]]:
    """Return the module paths listed under each group heading of the Members section."""
    groups: dict[str, list[str]] = {}
    title = ""
    for line in section(page, "Members"):
        if line.startswith("### "):
            title = line.removeprefix("### ")
            groups[title] = []
        elif match := MEMBERS.fullmatch(line):
            groups[title] += [f"{match['folder']}/{name}.py" for name in re.findall(r"\w+", match["names"])]
    return groups


def marks(page: str) -> dict[str, str]:
    """Return the mark of each group row of the Groups table."""
    rows = [[cell.strip() for cell in line.strip("|").split("|")] for line in section(page, "Groups") if line]
    return {row[0]: row[-1] for row in rows[2:]}


def faults(page: str, found: set[str]) -> list[str]:
    """Return one line per module that is not in exactly one group and per group whose mark or listing is off."""
    groups, marked = members(page), marks(page)
    listed = Counter(path for paths in groups.values() for path in paths)
    failing = {line.removeprefix("- ") for line in section(page, "Failing groups") if line.startswith("- ")}
    lines = [line for line in section(page, "Members") if line and not line.startswith("### ")]
    return [
        *(f"member line cannot be read: {line}" for line in lines if not MEMBERS.fullmatch(line)),
        *(f"{path} stands in no group" for path in sorted(found - listed.keys())),
        *(f"{path} is listed but gone" for path in sorted(listed.keys() - found)),
        *(f"{path} is listed {count} times" for path, count in sorted(listed.items()) if count > 1),
        *(f"{title} has no members or no table row" for title in sorted(groups.keys() ^ marked.keys())),
        *(f"{title} lists no module" for title, paths in sorted(groups.items()) if not paths),
        *(f"{title} has the mark {mark}" for title, mark in sorted(marked.items()) if mark not in MARKS),
        *(
            f"{title} differs between its mark and the failing list"
            for title in sorted(failing ^ {title for title, mark in marked.items() if mark == "fails"})
        ),
    ]


def deletion_faults(page: str, found: set[str]) -> list[str]:
    """Return one line per failing group with no order, deletion with no commit or module left, and unproven unknown."""
    deleted = {row[0]: row for row in rows(page, "Deleted groups")}
    unknown = {title for title, mark in marks(page).items() if mark == "unknown"}
    proofs = {row[0] for row in rows(page, "What would prove an unknown group") if row[1]}
    return [
        *(
            f"{row[0]} fails and names no operator order"
            for row in rows(page, "Groups")
            if row[-1] == "fails" and "operator order" not in " ".join(row)
        ),
        *(f"{title} names no commit" for title, row in deleted.items() if not COMMIT.fullmatch(row[2])),
        *(
            f"{title} names no module"
            for title, row in deleted.items()
            if not re.findall(r"`(scripts/[\w/]+\.py)`", row[1])
        ),
        *(
            f"{path} of {title} is still there"
            for title, row in deleted.items()
            for path in re.findall(r"`(scripts/[\w/]+\.py)`", row[1])
            if path in found
        ),
        *(f"{title} differs between its mark and the proofs" for title in sorted(unknown ^ proofs)),
    ]


def _git(root: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, check=True).stdout


def faults_at(root: Path, revision: str) -> list[str]:
    """Return every fault of the page at a revision against the modules that revision holds."""
    page = _git(root, "show", f"{revision}:{PAGE}")
    found = coordination(_git(root, "ls-tree", "-r", "--name-only", "-z", revision, "scripts/").split("\0"))
    return [*faults(page, found), *deletion_faults(page, found)]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", required=True)
    root, base = Path.cwd(), parser.parse_args(argv).base
    before = set(faults_at(root, _git(root, "merge-base", base, "HEAD").strip()))
    errors = [fault for fault in faults_at(root, "HEAD") if fault not in before]
    print(f"module groups page: {len(errors)} new faults")
    for error in errors:
        print(f"::error::{error}; correct {PAGE}")
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
