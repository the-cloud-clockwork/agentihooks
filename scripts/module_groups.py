"""The module groups page read against the coordination modules it lists, and the Python files and modules every
contributor page names read against the tree.

The pages' own test and the check before a push call the same functions. As a command it refuses a push that leaves a
page with a fault the merge base does not have."""

import argparse
import json
import re
import subprocess
from collections import Counter
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from functools import cached_property
from pathlib import Path

PAGE = "docs/reference/module-groups.md"
ABSENT = "tests/DOCS_ABSENT_NAMES.json"
REMEDY = f"correct the page, or list a sample name or a name of another repository in {ABSENT}"
HISTORY = ("CHANGELOG.md", "Swarm-v2.md")
PAST = "docs/research/"
NAMED_FILE = re.compile(r"[\w./+-]+")
NAMED_MODULE = re.compile(r"(?<![\w./@-])(?:hooks|scripts|tests)(?:\.[A-Za-z_]\w*)+(?![\w/-])")
SUFFIXES = (".json", ".log", ".md", ".py", ".sh", ".toml", ".txt", ".yaml", ".yml")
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
    return {row[0]: row[-1] for row in rows(page, "Groups")}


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


@dataclass(frozen=True)
class Tree:
    """The tracked paths of a checkout or a revision, with the reader of their text."""

    paths: frozenset[str]
    read: Callable[[str], str]

    @cached_property
    def endings(self) -> frozenset[str]:
        """Every Python file as its path and as each shorter ending of it, down to the bare file name."""
        files = [path.split("/") for path in self.paths if path.endswith(".py")]
        return frozenset("/".join(parts[start:]) for parts in files for start in range(len(parts)))

    @cached_property
    def folders(self) -> frozenset[str]:
        """Every folder that holds a Python file at any depth."""
        files = [path.split("/") for path in self.paths if path.endswith(".py")]
        return frozenset("/".join(parts[:end]) for parts in files for end in range(1, len(parts)))

    def leads(self, module: str) -> bool:
        """Return whether a dotted name is a module, a package or a name one of them holds."""
        parts = module.split(".")
        for end in range(len(parts), 0, -1):
            path = "/".join(parts[:end])
            if f"{path}.py" in self.paths:
                return True
            if path in self.folders:
                start = f"{path}/__init__.py"
                return end == len(parts) or (
                    start in self.paths and re.search(rf"\b{parts[end]}\b", self.read(start)) is not None
                )
        return False


def contributor_page(path: str) -> bool:
    """Return whether a path is a Markdown page at the root or below docs that tells how things are now."""
    placed = path.startswith("docs/") or "/" not in path
    return placed and path.endswith(".md") and path not in HISTORY and not path.startswith(PAST)


class DeletedSections:
    def sub(self, replacement: str, text: str) -> str:
        kept: list[str] = []
        deleted = False
        lines = text.split("\n")
        for index, line in enumerate(lines):
            if line.startswith("## "):
                deleted = line.startswith("## Deleted")
                if deleted:
                    kept.append(replacement)
            if not deleted:
                kept.append(line)
                if index < len(lines) - 1:
                    kept.append("\n")
        return "".join(kept)


DELETED = DeletedSections()


def named_files(text: str) -> set[str]:
    found: set[str] = set()
    for match in NAMED_FILE.finditer(text):
        if match.start() and text[match.start() - 1] in "~<>{}$*":
            continue
        parts = match.group().split("/")
        first = 0
        while first < len(parts) and parts[first] in {".", ".."}:
            first += 1
        parts = parts[first:]
        selected: tuple[int, int] | None = None
        for index, part in enumerate(parts):
            if part and part[0] not in ".+":
                offset = part.find(".py", 1)
                while offset >= 0:
                    end = offset + 3
                    if end < len(part):
                        if part[end] == ".":
                            selected = (index, end)
                    elif index == len(parts) - 1 and (match.end() == len(text) or text[match.end()] != "*"):
                        selected = (index, end)
                    offset = part.find(".py", end)
            folder = part.removeprefix(".")
            if not folder or folder[0] in ".+":
                break
        if selected:
            index, end = selected
            found.add("/".join([*parts[:index], parts[index][:end]]))
    return found


def absent_names(page: str, tree: Tree) -> set[str]:
    """Return the Python files and modules a page names outside its deleted sections that the tree does not hold."""
    text = DELETED.sub("", page)
    files = named_files(text) - tree.endings
    named = {name for name in NAMED_MODULE.findall(text) if not name.endswith(SUFFIXES)}
    return files | {name for name in named if not tree.leads(name)}


def name_faults(tree: Tree) -> list[str]:
    """Return one line per name of a contributor page that does not exist and per listed name that needs no entry."""
    found = {path: absent_names(tree.read(path), tree) for path in tree.paths if contributor_page(path)}
    listed: dict[str, list[str]] = json.loads(tree.read(ABSENT)) if ABSENT in tree.paths else {}
    return sorted(
        [
            *(
                f"{page} names {name}, which does not exist"
                for page, names in found.items()
                for name in names - {*listed.get(page, [])}
            ),
            *(
                f"{page} needs no entry for {name} in {ABSENT}"
                for page, names in listed.items()
                for name in {*names} - found.get(page, set())
            ),
        ]
    )


def checkout(root: Path) -> Tree:
    """Return the tracked files that stand in a checkout."""
    paths = [path for path in _git(root, "ls-files", "-z").split("\0") if path and (root / path).is_file()]
    return Tree(frozenset(paths), lambda path: (root / path).read_text(encoding="utf-8"))


def _git(root: Path, *args: str) -> str:
    return subprocess.run(["git", "-C", str(root), *args], capture_output=True, text=True, check=True).stdout


def committed(root: Path, revision: str) -> Tree:
    """Return the files of a revision."""
    paths = _git(root, "ls-tree", "-r", "--name-only", "-z", revision).split("\0")
    return Tree(frozenset(filter(None, paths)), lambda path: _git(root, "show", f"{revision}:{path}"))


def faults_at(root: Path, revision: str) -> list[str]:
    """Return every fault of the page at a revision against the modules that revision holds."""
    page = _git(root, "show", f"{revision}:{PAGE}")
    found = coordination(_git(root, "ls-tree", "-r", "--name-only", "-z", revision, "scripts/").split("\0"))
    return [*faults(page, found), *deletion_faults(page, found)]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", required=True)
    root, base = Path.cwd(), parser.parse_args(argv).base
    fork = _git(root, "merge-base", base, "HEAD").strip()
    before = set(faults_at(root, fork)) if _git(root, "ls-tree", "--name-only", fork, PAGE) else set[str]()
    errors = [f"{fault}; correct {PAGE}" for fault in faults_at(root, "HEAD") if fault not in before]
    if names := name_faults(committed(root, "HEAD")):
        known = {*name_faults(committed(root, fork))}
        errors += [f"{fault}; {REMEDY}" for fault in names if fault not in known]
    print(f"module groups page: {len(errors)} new faults")
    for error in errors:
        print(f"::error::{error}")
    return 1 if errors else 0


if __name__ == "__main__":
    raise SystemExit(main())
