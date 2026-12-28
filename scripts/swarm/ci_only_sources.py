"""Which GitHub workflow steps start a script of a landed tree, and what else names it.

A script is placed when every file that names it is a workflow, a GitHub action or a script placed the same way, and a
workflow step stands at the top. Each script is judged alone by who names it: its path, its module, a listing or a
computed name of its folder. A name put together wholly from outside the tree is not seen.
"""

import ast
import contextlib
import io
import json
import re
import tarfile
from collections.abc import Callable, Iterator, Mapping
from functools import cached_property
from hashlib import sha256
from importlib.util import resolve_name
from pathlib import Path, PurePosixPath
from typing import Any, NamedTuple

import yaml

from scripts.swarm import done_gate, github_reads, merge_queue
from scripts.tick.deadline import Deadline

CI, WORKFLOWS = ".github/", ".github/workflows/"
YAML = (".yml", ".yaml")
ACTIONS = ("/action.yml", "/action.yaml")
SCRIPTS = (".py", ".sh")
CI_SCRIPTS = (*SCRIPTS, ".cjs", ".js")
LISTS = (".test_durations", ".gitignore", "coverage.xml", "evidence/")
IGNORES = (".dockerignore", ".corpus.yaml")
WORD = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_-"
PATH = f"{WORD}.@/"
LEAD = 200
LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)
LISTING = re.compile(r"\b(?:iter_modules|walk_packages|iterdir|glob|rglob|listdir|scandir)\b")
OWN_FOLDER = re.compile(r"__(?:file|path)__")
OWN_PACKAGE = re.compile(r"\{__(?:package|name)__\}")
BESIDE = re.compile(r"/(?:\$\{?\w+\}?|\*)\.(?:sh|py)\b")
COMPUTED = r"[/.](?:[*{$%]|[\"']\s*[+%])"
ENDS = re.compile(r"[\s\"'`,;)\]|]")
WRITES = re.compile(r"(?:^COPY\b.*<<.*|>\s*[\"']?)$")
READ_S = 60
UNSTARTED = "no workflow step starts it"
NAMED = "it is also named in {by}"
RULE = sha256(Path(__file__).read_bytes()).hexdigest()[:12]


class Step(NamedTuple):
    """A step of a job as a run shows them; an expression in a name stands for any text."""

    workflow: str
    job: str
    name: str


class Held(NamedTuple):
    """A file that keeps its fresh session check, and why."""

    path: str
    why: str


Placed = dict[str, frozenset[Step]]


def _shared(folders: tuple[str, ...], parts: tuple[str, ...]) -> int:
    count = 0
    for left, right in zip(reversed(folders), reversed(parts), strict=False):
        if left != right:
            break
        count += 1
    return count


def _folders(path: str) -> tuple[str, ...]:
    return PurePosixPath(path).parent.parts


def _load(text: str) -> dict[str, Any]:
    try:
        body = yaml.load(text, Loader=LOADER)
    except yaml.YAMLError:
        return {}
    return body if isinstance(body, dict) else {}


def _writes(base: str, text: str) -> bool:
    """Whether the text itself makes a file of that name, by a redirect or a COPY of text it holds."""
    for line in text.splitlines():
        head, found, _ = line.partition(base)
        if found and WRITES.search(head.rstrip(PATH)):
            return True
    return False


def _imported(path: str, text: str) -> Iterator[tuple[str, list[str]]]:
    """The modules a Python file imports, each with the names taken from it; none from a file Python cannot load."""
    with contextlib.suppress(SyntaxError, ValueError, ImportError):
        for node in ast.walk(ast.parse(text)):
            if isinstance(node, ast.Import):
                yield from ((alias.name, []) for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                name = node.module or ""
                if node.level:
                    name = resolve_name("." * node.level + name, ".".join(_folders(path)))
                yield name, [alias.name for alias in node.names]


class Tree:
    """The files of one commit, and the text of those that can start something."""

    def __init__(self, paths: frozenset[str], texts: Mapping[str, str]) -> None:
        self.paths, self.texts = paths, texts

    @cached_property
    def _same_name(self) -> dict[str, list[str]]:
        found: dict[str, list[str]] = {}
        for path in self.paths:
            found.setdefault(PurePosixPath(path).name, []).append(path)
        return found

    @cached_property
    def _workflows(self) -> dict[str, dict[str, Any]]:
        return {
            path: _load(text) for path, text in self.texts.items() if path.startswith(WORKFLOWS) and path.endswith(YAML)
        }

    def _path_named(self, target: str, where: str, text: str) -> bool:
        base = PurePosixPath(target).name
        at = text.find(base)
        while at >= 0:
            end = at + len(base)
            after = text[end : end + 2]
            lead = text[max(0, at - LEAD) : at]
            prefix = lead[len(lead.rstrip(PATH)) :]
            whole = after[:1] not in WORD if after else True
            suffixed = after[:1] == "." and after[1:] and after[1:] in WORD
            if whole and not suffixed and (not prefix or prefix.endswith("/")):
                known = lead[: len(lead) - len(prefix)].endswith("$")
                if self._means(target, where, text, prefix.split("/")[1 if known else 0 :]):
                    return True
            at = text.find(base, end)
        return False

    def _means(self, target: str, where: str, text: str, prefix: list[str]) -> bool:
        """Whether a name after those folders means the target and no other file of the same name."""
        base = PurePosixPath(target).name
        parts = tuple(part for part in prefix if part not in ("", "."))
        if ".." in parts:
            parts = parts[len(parts) - parts[::-1].index("..") :]
        if not parts:
            for near in (PurePosixPath(where).parent / base, PurePosixPath(base)):
                if str(near) in self.paths:
                    return str(near) == target
        score = _shared(_folders(target), parts)
        if any(_shared(_folders(other), parts) > score for other in self._same_name.get(base, [])):
            return False
        return bool(score) or not _writes(base, text)

    def _module_named(self, target: str, where: str, text: str) -> bool:
        module = target.removesuffix(".py").removesuffix("/__init__").replace("/", ".")
        parent, _, stem = module.rpartition(".")
        if stem not in text:
            return False
        if parent:
            package, last = re.escape(parent), re.escape(parent.rpartition(".")[2])
            whole = rf"(?<![\w.]){re.escape(module)}(?!\w)|from\s+{package}\s+import\s[^\n]*\b{re.escape(stem)}\b"
            quoted = rf"[\"']{re.escape(stem)}[\"']"
            if re.search(whole, text) or re.search(quoted, text) and re.search(rf"\b{last}\b", text):
                return True
        if not where.endswith(".py"):
            return False
        names = {module, stem} if _folders(where) == _folders(target) else {module}
        return any(
            name in names or name == parent and bool({stem, "*"} & set(taken)) for name, taken in _imported(where, text)
        )

    def _folder_named(self, target: str, where: str, text: str) -> bool:
        folders = _folders(target)
        lines = [line for line in text.splitlines() if LISTING.search(line)]
        if folders == _folders(where) and (
            BESIDE.search(text) or OWN_PACKAGE.search(text) or any(OWN_FOLDER.search(line) for line in lines)
        ):
            return True
        if not folders or folders[-1] not in text:
            return False
        last = re.escape(folders[-1])
        for match in re.finditer(rf"\b{last}{COMPUTED}", text):
            start = match.start() + len(folders[-1])
            head = text[max(0, start - LEAD) : start]
            parts = tuple(part for part in re.split(r"[/.]", head[len(head.rstrip(PATH)) :]) if part)
            ending = PurePosixPath(ENDS.split(text[start + 1 : start + LEAD])[0]).suffix
            other = re.fullmatch(r"\.\w+", ending) and ending != PurePosixPath(target).suffix
            if not other and _shared(folders, parts) == min(len(folders), len(parts)):
                return True
        return any(re.search(rf"\b{last}\b", line) for line in lines)

    def names(self, target: str, where: str, text: str) -> bool:
        """Whether the text of a file names the target as something it can start."""
        return (
            self._path_named(target, where, text)
            or target.endswith(".py")
            and self._module_named(target, where, text)
            or self._folder_named(target, where, text)
        )

    def _starts(self, target: str, where: str, step: dict[str, Any]) -> bool:
        used = str(step.get("uses", ""))
        if target.endswith(ACTIONS):
            return used.startswith("./") and used.endswith(f"/{PurePosixPath(target).parent}")
        lines = str(step.get("run", "")).splitlines()
        return self.names(target, where, "\n".join(line for line in lines if not line.lstrip().startswith("#")))

    def _jobs(self, workflow: str, below: tuple[str, ...] = ()) -> Iterator[tuple[str, str]]:
        """The workflows whose runs hold the jobs of this one, each with what stands before a job's name there."""
        body = self._workflows[workflow]
        events = body.get("on", body.get(True)) or {}
        if set([events] if isinstance(events, str) else events) - {"workflow_call"}:
            yield workflow, ""
        for caller, other in self._workflows.items():
            for key, job in other.get("jobs", {}).items():
                if caller not in (workflow, *below) and str(job.get("uses", "")).removeprefix("./") == workflow:
                    for top, before in self._jobs(caller, (workflow, *below)):
                        yield top, f"{before}{job.get('name') or key} / "

    def _steps(self, target: str, workflow: str) -> Iterator[Step]:
        for key, job in self._workflows[workflow].get("jobs", {}).items():
            for step in job.get("steps", []):
                if step.get("continue-on-error") or job.get("continue-on-error"):
                    continue
                if self._starts(target, workflow, step):
                    command = str(step.get("run") or step.get("uses")).strip().splitlines()[0]
                    title = str(step.get("name") or f"Run {command}")
                    for top, before in self._jobs(workflow):
                        yield Step(top, f"{before}{job.get('name') or key}", title)

    def _namers(self, target: str) -> Iterator[str]:
        """The files that name the target, workflows left out."""
        for where, text in self.texts.items():
            if where == target or where.startswith((WORKFLOWS, *LISTS)) or where.endswith(IGNORES):
                continue
            if where.startswith(CI) and where.endswith(ACTIONS):
                steps = _load(text).get("runs", {}).get("steps", [])
                if any(self._starts(target, where, step) for step in steps):
                    yield where
            elif (not where.startswith(CI) or where.endswith(CI_SCRIPTS)) and self.names(target, where, text):
                yield where

    def place(self, target: str) -> frozenset[Step] | Held:
        """The steps that start the target, or what holds it."""
        if target not in self.paths or not target.endswith(SCRIPTS):
            return Held(target, UNSTARTED)
        steps: dict[str, set[Step]] = {}
        named: dict[str, list[str]] = {}
        first = {target: ""}
        waiting = [target]
        while waiting:
            path = waiting.pop()
            named[path] = list(self._namers(path))
            for where in named[path]:
                if not where.startswith(CI) and not where.endswith(SCRIPTS):
                    return Held(target, NAMED.format(by=first[path] or where))
                if where not in first:
                    first[where] = first[path] or where
                    waiting.append(where)
            steps[path] = {step for workflow in self._workflows for step in self._steps(path, workflow)}
        started = {path for path, found in steps.items() if found}
        while more := {path for path, by in named.items() if path not in started and started & set(by)}:
            started |= more
        if loose := sorted(set(named) - started):
            return Held(target, UNSTARTED if target in loose else NAMED.format(by=first[loose[0]]))
        return frozenset(step for found in steps.values() for step in found)


def _tree(repo: str, sha: str, paths: frozenset[str]) -> Tree:
    content = merge_queue.READER.download(f"repos/{repo}/tarball/{sha}", deadline=Deadline.after(READ_S))
    texts: dict[str, str] = {}
    with tarfile.open(fileobj=io.BytesIO(content)) as archive:
        for entry in archive:
            path = entry.name.partition("/")[2]
            if path not in paths or not (path.startswith(CI) or done_gate.visible(path)):
                continue
            held = archive.extractfile(entry) if entry.isfile() else None
            if held is not None:
                texts[path] = held.read().decode(errors="replace")
    return Tree(paths, texts)


def _judged(repo: str, sha: str, scripts: list[str], read: Callable[[str], Any]) -> str:
    listed = read(f"repos/{repo}/git/trees/{sha}?recursive=1")
    if listed["truncated"]:
        return json.dumps({"held": Held(scripts[0], "GitHub did not return the whole tree of its commit")})
    paths = frozenset(row["path"] for row in listed["tree"] if row["type"] == "blob")
    if absent := [script for script in scripts if script not in paths]:
        return json.dumps({"held": Held(absent[0], UNSTARTED)})
    tree = _tree(repo, sha, paths)
    placed: dict[str, list[Step]] = {}
    for script in scripts:
        found = tree.place(script)
        if isinstance(found, Held):
            return json.dumps({"held": found})
        placed[script] = sorted(found)
    return json.dumps({"placed": placed})


def place(repo: str, sha: str, scripts: set[str], read: Callable[[str], Any]) -> Placed | Held:
    """The steps that start each script in the tree of the commit, or the first one that keeps its check. The answer
    for a commit is kept on the host, since its tree never changes."""
    asked = sorted(scripts)
    key = sha256("\n".join(asked).encode()).hexdigest()
    answer = json.loads(
        github_reads.job_log(f"repos/{repo}/started/{sha}/{RULE}/{key}", lambda: _judged(repo, sha, asked, read))
    )
    if "held" in answer:
        return Held(*answer["held"])
    return {path: frozenset(Step(*step) for step in steps) for path, steps in answer["placed"].items()}
