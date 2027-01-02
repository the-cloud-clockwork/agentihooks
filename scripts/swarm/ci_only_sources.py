"""Which GitHub workflow steps start a script of a landed tree, and what else names it; and which jobs of a run show a
workflow or an action that a commit changed.

A script is placed when every file that names it is a workflow, a GitHub action or a script placed the same way, and a
workflow step stands at the top. Each script is judged alone by who names it: its path, its module, a listing or a
computed name of its folder. A name put together wholly from outside the tree is not seen.
"""

import ast
import base64
import contextlib
import io
import itertools
import json
import math
import re
import sys
import tarfile
import zlib
from collections.abc import Callable, Iterable, Iterator, Mapping
from functools import cache, cached_property
from hashlib import sha256
from importlib.util import resolve_name
from pathlib import Path, PurePosixPath
from typing import Any, NamedTuple, cast
from urllib.parse import quote

import yaml

from scripts.ci_lab import expressions
from scripts.swarm import done_gate, merge_queue, store
from scripts.tick.deadline import Deadline, nearest

CI, WORKFLOWS = ".github/", ".github/workflows/"
CALLED = frozenset(("workflow_call",))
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
JOINED = r"[\"'/]{last}[\"']\s*/\s*(?:[A-Za-z_]\w*\b(?![\"'])|f[\"'])"
CUT = re.compile(r"&&|\|\||[;|\n]")
INSIDE = re.compile(r"\$\(([^()]*)\)")
ASSIGNED = re.compile(r"[A-Za-z_]\w*=")
BOUND = re.compile(r"(?:for\s+)?(\w+)\s*(?::[^=\n]{1,80})?(?:=|in\s)")
SPAN = re.compile(r"\d+[smh]?")
WRAPPERS = frozenset(("if", "!", "then", "do", "else", "elif", "while", "until", "time", "timeout"))
PASSING = WRAPPERS | {"env", "sudo", "nice", "uv", "run", "exec"}
RUNNERS = frozenset(("bash", "sh", "zsh", "python", "python3", "node", "source", ".", "from", "import"))
MAY_FAIL = ("|| true", "|| :")
READ_S = 60
FILES, TEXT_BYTES, TREE_BYTES = 200_000, 8_000_000, 400_000_000
ANY = "${{ }}"
EXPRESSION = re.compile(r"\$\{\{.*?\}\}")
JOBS = ".github/jobs/"
OWN_REF = re.compile(r"(?:\$\{\{ *github\.(?:workflow_)?sha *\}\}|dev)?")
RUNS_ALWAYS = ("", "always()", "!cancelled()")
UNSTARTED = "no workflow step starts it"
UNSHOWN = "no run on dev can show it"
NAMED = "it is also named in {by}"
EVENTS = ("push", "workflow_dispatch", "schedule")
RESULTS = ("success", "failure", "cancelled", "skipped")
STATUS = re.compile(r"\b(always|cancelled|failure|success)\(\)")
CASES = 4096
JUDGE = sha256(
    b"".join(Path(source).read_bytes() for source in (__file__, expressions.__file__)) + sys.version.encode()
).hexdigest()
KEPT_S = 30 * 24 * 60 * 60


class Step(NamedTuple):
    """A step of a job as a run shows them; an expression in a name stands for any text. Without a step name it is the
    job itself, which counts only while no job named like ``among`` is red in that run."""

    workflow: str
    job: str
    name: str
    among: str = ""


class Edit(NamedTuple):
    """A workflow or an action a commit changed, and its path before that commit, empty when it was new."""

    path: str
    commit: str
    before: str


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
    return tuple(path.split("/")[:-1])


def _load(text: str) -> dict[Any, Any]:
    try:
        body = yaml.load(text, Loader=LOADER)
    except yaml.YAMLError:
        return {}
    return cast(dict[Any, Any], body) if isinstance(body, dict) else {}


def is_workflow(path: str) -> bool:
    return path.startswith(WORKFLOWS) and path.endswith(YAML)


def is_action(path: str) -> bool:
    return path.startswith(CI) and path.endswith(ACTIONS)


def _starts_on(event: str, key: str, jobs: Mapping[str, Any], known: dict[str, bool]) -> bool:
    """Whether a run of an event may start a job, by its condition and those of the jobs it needs. A condition that
    cannot be read, or has more than CASES cases, may be met."""
    if key in known:
        return known[key]
    known[key] = True
    job: Any = jobs.get(key)
    if not isinstance(job, dict):
        return True
    body = cast(dict[str, Any], job)
    needs: Any = body.get("needs") or []
    needed: list[str] = [needs] if isinstance(needs, str) else needs
    idle = {need for need in needed if not _starts_on(event, need, jobs, known)}
    known[key] = _may_hold(body.get("if"), event, needed, idle)
    return known[key]


def _may_hold(condition: Any, event: str, needed: list[str], idle: set[str]) -> bool:
    """Whether any outcome of the needed jobs meets a job's condition; the idle ones among them are always skipped."""
    written = "" if condition is None else str(condition).lower() if isinstance(condition, bool) else str(condition)
    wrapped = expressions.WRAPPED.fullmatch(written)
    asked = (wrapped[1] if wrapped else written).strip() or "true"
    if not STATUS.search(asked):
        asked = f"success() && ({asked})"
    asked = STATUS.sub(lambda found: found[0] if found[1] == "always" else f"status.{found[1]}", asked)
    values: dict[str, tuple[str, ...]] = {
        "github.event_name": (event,),
        "status.success": ("",) if idle else ("true", ""),
        "status.failure": ("true", ""),
        "status.cancelled": ("", "true"),
        **{f"needs.{need}.result": ("skipped",) if need in idle else RESULTS for need in needed},
    }
    names = sorted(expressions.reads(asked, ()))
    if not values.keys() >= set(names) or math.prod(len(values[name]) for name in names) > CASES:
        return True
    try:
        return any(
            expressions.evaluate(asked, dict(zip(names, case, strict=True)))
            for case in itertools.product(*(values[name] for name in names))
        )
    except ValueError:
        return True


def _landed(job: dict[str, Any], step: dict[str, Any]) -> bool:
    """Whether the folder a step takes its action from holds the commit of the run, not one an input or a base names. Not
    in a job whose name is one expression, since a run could show any job under it."""
    if not EXPRESSION.sub("", str(job.get("name") or CI)).strip():
        return False
    folder = PurePosixPath(str(step.get("uses", "")).removeprefix("./").partition(CI)[0] or ".")
    taken: list[dict[str, Any]] = [
        other.get("with") or {}
        for other in job.get("steps", [])
        if str(other.get("uses", "")).startswith("actions/checkout@")
    ]
    return all(
        not found.get("repository") and OWN_REF.fullmatch(str(found.get("ref") or ""))
        for found in taken
        if PurePosixPath(str(found.get("path") or ".")) == folder
    )


def _starts_a_file(command: str) -> bool:
    """Whether a shell command runs a file or a module of the tree: not one that only reads, copies or tests it."""
    words = command.split()
    for at, word in enumerate(words):
        bare = word.strip("\"'(){}!&")
        if not bare or bare in PASSING or bare.startswith("-") or ASSIGNED.match(bare) or SPAN.fullmatch(bare):
            continue
        name, rest = bare.rpartition("/")[2], words[at + 1 :]
        if name.endswith(CI_SCRIPTS):
            return True
        if name not in RUNNERS and not (name.startswith("$") and rest[:1] == ["-m"]) or rest[:1] == ["-n"]:
            return False
        return "-m" not in rest or "." in "".join(rest[rest.index("-m") + 1 :][:1])
    return False


def _started(text: str) -> str:
    """The commands of a shell text that start a file and whose failure is not passed over."""
    lines = text.replace("\\\n", " ").splitlines()
    kept = "\n".join(line for line in lines if not line.rstrip().endswith(MAY_FAIL))
    return "\n".join(part for part in (*CUT.split(kept), *INSIDE.findall(kept)) if _starts_a_file(part))


def _writes(base: str, text: str) -> bool:
    """Whether the text itself makes a file of that name, by a redirect or a COPY of text it holds."""
    for line in text.splitlines():
        head, found, _ = line.partition(base)
        before = head.rstrip(PATH).rstrip(" \"'")
        if found and (before.endswith(">") or line.startswith("COPY ") and "<<" in before):
            return True
    return False


def _statements(syntax: ast.Module) -> Iterator[ast.AST]:
    """Every statement of a file, at any depth, without the expressions inside them."""
    waiting: list[ast.AST] = [syntax]
    while waiting:
        node = waiting.pop()
        yield node
        for block in ("body", "orelse", "finalbody", "handlers", "cases"):
            waiting += getattr(node, block, ())


def _imported(path: str, text: str) -> Iterator[tuple[str, list[str]]]:
    """The modules a Python file imports, each with the names taken from it; none from a file Python cannot load."""
    try:
        syntax = ast.parse(text)
    except (SyntaxError, ValueError):
        return
    for node in _statements(syntax):
        if isinstance(node, ast.Import):
            yield from ((alias.name, []) for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            name = node.module or ""
            if node.level:
                with contextlib.suppress(ImportError):
                    name = resolve_name("." * node.level + name, ".".join(_folders(path)))
            yield name, [alias.name for alias in node.names]


def _listed(last: str, text: str) -> bool:
    """Whether a line lists the folder of that name, or a name the text bound to it on another line."""
    if not LISTING.search(text):
        return False
    lines = text.splitlines()
    listing = [line for line in lines if LISTING.search(line)]
    word = re.compile(rf"\b{re.escape(last)}\b")
    if any(word.search(line) for line in listing):
        return True
    quoted = re.compile(rf"[\"'/]{re.escape(last)}[\"']")
    bound = {found[1] for line in lines if quoted.search(line) and (found := BOUND.match(line.strip()))}
    return any(re.search(rf"\b{name}\b", line) for name in bound for line in listing)


def _lists_own_folder(text: str) -> bool:
    """Whether a text starts a computed name beside itself, or lists the folder or the package it stands in."""
    return bool(
        BESIDE.search(text)
        or OWN_PACKAGE.search(text)
        or OWN_FOLDER.search(text)
        and any(LISTING.search(line) and OWN_FOLDER.search(line) for line in text.splitlines())
    )


def _folder_reference(target: str, folders: tuple[str, ...], text: str) -> bool:
    last = re.escape(folders[-1])
    for match in re.finditer(rf"\b{last}{COMPUTED}", text):
        start = match.start() + len(folders[-1])
        head = text[max(0, start - LEAD) : start]
        parts = tuple(part for part in re.split(r"[/.]", head[len(head.rstrip(PATH)) :]) if part)
        ending = PurePosixPath(ENDS.split(text[start + 1 : start + LEAD])[0]).suffix
        other = re.fullmatch(r"\.\w+", ending) and ending != PurePosixPath(target).suffix
        if not other and _shared(folders, parts) == min(len(folders), len(parts)):
            return True
    return bool(re.search(JOINED.format(last=last), text)) or _listed(folders[-1], text)


def _path_choices(node: ast.AST, bound: Mapping[str, tuple[str, ...]]) -> list[tuple[str | None, ...]]:
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [(node.value,)]
    if isinstance(node, ast.Name) and node.id in bound:
        return [(value,) for value in bound[node.id]]
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Div):
        left, right = _path_choices(node.left, bound), _path_choices(node.right, bound)
        if len(left) * len(right) <= 128:
            return [(*before, *after) for before in left for after in right]
    return [(None,)]


def _literal_names(node: ast.AST) -> tuple[str, ...] | None:
    if not isinstance(node, (ast.Tuple, ast.List, ast.Set)):
        return None
    values = tuple(
        value.value for value in node.elts if isinstance(value, ast.Constant) and isinstance(value.value, str)
    )
    return values if len(values) == len(node.elts) and len(values) <= 128 else None


def _path_bindings(node: ast.AST, parents: Mapping[ast.AST, ast.AST]) -> dict[str, tuple[str, ...]]:
    bound: dict[str, tuple[str, ...]] = {}
    seen: set[str] = set()
    while node in parents:
        child, node = node, parents[node]
        if isinstance(child, ast.comprehension):
            return {}
        if not isinstance(node, (ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)):
            continue
        for generator in reversed(node.generators):
            for name in ast.walk(generator.target):
                if not isinstance(name, ast.Name) or name.id in seen:
                    continue
                seen.add(name.id)
                values = _literal_names(generator.iter)
                if isinstance(generator.target, ast.Name) and values is not None:
                    bound[name.id] = values
    return bound


def _under_path(target: str, choice: tuple[str | None, ...]) -> bool:
    parts: list[str | None] = []
    for value in choice:
        parts.extend(PurePosixPath(value).parts if value is not None else (None,))
    if parts[:1] == [None]:
        parts = parts[1:]
    if ".." in parts or parts[:1] == ["/"]:
        return True
    wanted = PurePosixPath(target).parts
    for index, part in enumerate(parts):
        if part is None:
            return True
        if index >= len(wanted) or wanted[index] != part:
            return False
    return True


def _folder_text(target: str, text: str) -> str:
    try:
        syntax = ast.parse(text)
    except (SyntaxError, ValueError, RecursionError):
        return text
    parents = {child: node for node in ast.walk(syntax) for child in ast.iter_child_nodes(node)}
    lines = text.encode().splitlines(keepends=True)
    offsets = [0, *itertools.accumulate(len(line) for line in lines)]
    hidden: list[tuple[int, int]] = []
    last = _folders(target)[-1]
    for node in ast.walk(syntax):
        if not isinstance(node, ast.Constant) or not isinstance(node.value, str):
            continue
        if last not in PurePosixPath(node.value).parts:
            continue
        if isinstance(parents.get(node), (ast.Tuple, ast.List, ast.Set)):
            continue
        joined: ast.AST = node
        while isinstance(parent := parents.get(joined), ast.BinOp) and isinstance(parent.op, ast.Div):
            joined = parent
        choices = _path_choices(joined, _path_bindings(joined, parents))
        if any(_under_path(target, choice) for choice in choices):
            continue
        if node.end_lineno is not None and node.end_col_offset is not None:
            hidden.append(
                (offsets[node.lineno - 1] + node.col_offset, offsets[node.end_lineno - 1] + node.end_col_offset)
            )
    content = bytearray(text.encode())
    for start, end in hidden:
        content[start:end] = bytes(10 if char == 10 else 32 for char in content[start:end])
    return content.decode()


class Tree:
    """The files of one commit, and the text of those that can start something."""

    def __init__(self, paths: frozenset[str], texts: Mapping[str, str]) -> None:
        self.paths, self.texts = paths, texts
        self._loaded, self._started, self._own_listed = cache(_load), cache(_started), cache(_lists_own_folder)

    @cached_property
    def _same_name(self) -> dict[str, list[str]]:
        found: dict[str, list[str]] = {}
        for path in self.paths:
            found.setdefault(PurePosixPath(path).name, []).append(path)
        return found

    @cached_property
    def _workflows(self) -> dict[str, dict[Any, Any]]:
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
        if folders == _folders(where) and self._own_listed(text):
            return True
        if not folders or folders[-1] not in text or not _folder_reference(target, folders, text):
            return False
        if where.endswith(".py"):
            return _folder_reference(target, folders, _folder_text(target, text))
        return folders[0] != ".github" or ".github" in text

    def names(self, target: str, where: str, text: str) -> bool:
        """Whether the text of a file names the target as something it can start."""
        return (
            self._path_named(target, where, text)
            or target.endswith(".py")
            and self._module_named(target, where, text)
            or self._folder_named(target, where, text)
        )

    def _starts(self, target: str, where: str, step: dict[str, Any]) -> bool:
        if target.endswith(ACTIONS):
            used = str(step.get("uses", ""))
            return used.startswith("./") and used.endswith(f"/{PurePosixPath(target).parent}")
        return self.names(target, where, self._started(str(step.get("run", ""))))

    def _jobs(self, workflow: str, below: tuple[str, ...] = ()) -> Iterator[tuple[str, str]]:
        """The workflows whose runs hold the jobs of this one, each with what stands before a job's name there."""
        body = self._workflows[workflow]
        events: Any = body.get("on", body.get(True)) or ()
        if {events} - CALLED if isinstance(events, str) else set(events) - CALLED:
            yield workflow, ""
        for caller, other in self._workflows.items():
            for key, job in other.get("jobs", {}).items():
                if caller not in (workflow, *below) and str(job.get("uses", "")).removeprefix("./") == workflow:
                    for top, before in self._jobs(caller, (workflow, *below)):
                        yield top, f"{before}{job.get('name') or key} / "

    def _ends(self, workflow: str, before: str, below: tuple[str, ...] = ()) -> Iterator[str]:
        """The names a run gives the last jobs of a workflow, those no other job of it waits for."""
        jobs = self._workflows[workflow].get("jobs", {})
        waits: list[Any] = [job.get("needs", []) for job in jobs.values()]
        needed: set[str] = {name for on in waits for name in ([on] if isinstance(on, str) else on)}
        for key, job in jobs.items():
            if key not in needed:
                yield from self._shown(key, job, before, (workflow, *below))

    def _shown(self, key: str, job: dict[str, Any], before: str, below: tuple[str, ...] = ()) -> Iterator[str]:
        """The names a run gives a job: its own, or the last jobs of the workflow it calls. None for a name that is
        one expression, since it could be any job."""
        name = str(job.get("name") or key)
        if not EXPRESSION.sub("", name).strip():
            return
        if not job.get("uses"):
            yield f"{before}{name}"
            return
        called = f"{WORKFLOWS}{str(job['uses']).partition('@')[0].rpartition(WORKFLOWS)[2]}"
        if called in self._workflows and called not in below:
            yield from self._ends(called, f"{before}{name} / ", below)
        else:
            yield f"{before}{name} / {ANY}"

    def _job(self, workflow: str, key: str) -> frozenset[Step]:
        """What shows that a job of a workflow ran and passed."""
        job = self._workflows[workflow]["jobs"][key]
        inside = f"{job.get('name') or key} / {ANY}" if job.get("uses") else ""
        return frozenset(
            Step(top, shown, "", f"{before}{inside}" if inside else shown)
            for top, before in self._jobs(workflow)
            for shown in self._shown(key, job, before)
        )

    def changed(self, path: str, old: dict[Any, Any], new: dict[Any, Any]) -> Placed | Held:
        """What shows each job a commit changed in a workflow, and the workflow itself when more than jobs changed. A
        job no dev run can start is left out: it has no step."""
        jobs: dict[str, Any] = self._workflows[path].get("jobs") or {}
        was: dict[str, Any] = old.get("jobs") or {}
        now: dict[str, Any] = new.get("jobs") or {}
        if not now:
            return Held(path, UNSHOWN)
        keys = [key for key, job in now.items() if was.get(key) != job and key in jobs]
        idle = {key for key in keys if not any(_starts_on(event, key, jobs, {}) for event in EVENTS)}
        placed: Placed = {f"job {key} of {path}": self._job(path, key) for key in keys if key not in idle}
        if not keys or {**old, "jobs": 0} != {**new, "jobs": 0}:
            placed[path] = frozenset(
                Step(top, shown, "", f"{before}{ANY}")
                for top, before in self._jobs(path)
                for shown in self._ends(path, before)
            )
        if not all(placed.values()):
            return Held(path, UNSHOWN)
        return placed | {f"job {key} of {path}": frozenset[Step]() for key in idle}

    def _always_used(self, action: str) -> set[str]:
        """The action and every action whose steps use it, straight or through one another, under no condition."""
        users, waiting = {action}, [action]
        while waiting:
            path = waiting.pop()
            for where, text in self.texts.items():
                if where in users or not is_action(where):
                    continue
                steps: list[dict[str, Any]] = self._loaded(text).get("runs", {}).get("steps", [])
                taken = [step for step in steps if self._starts(path, where, step)]
                if any(str(step.get("if", "")).strip("${} ") in RUNS_ALWAYS for step in taken):
                    users.add(where)
                    waiting.append(where)
        return users

    def _callers(self, action: str) -> Iterator[Step]:
        """What shows the jobs that hand the folder of a job action to the workflow they call."""
        asked = f'"{PurePosixPath(action).parent.relative_to(JOBS)}"'
        for workflow, body in self._workflows.items():
            for key, job in body.get("jobs", {}).items():
                if asked in str(job.get("with", {}).get("command", "")):
                    yield from self._job(workflow, key)

    def used(self, action: str) -> Placed | Held:
        """The steps and jobs that use an action, straight or through another action."""
        found: set[Step] = set()
        for path in self._always_used(action):
            found.update(step for workflow in self._workflows for step in self._steps(path, workflow, True))
            if path.startswith(JOBS):
                found.update(self._callers(path))
        return {action: frozenset(found)} if found else Held(action, UNSHOWN)

    def _steps(self, target: str, workflow: str, own: bool = False) -> Iterator[Step]:
        """The steps of a workflow that start the target; ``own`` leaves out one that takes it from another commit."""
        for key, job in self._workflows[workflow].get("jobs", {}).items():
            for step in job.get("steps", []):
                if step.get("continue-on-error") or job.get("continue-on-error") or own and not _landed(job, step):
                    continue
                if self._starts(target, workflow, step):
                    command = str(step.get("run") or step.get("uses")).strip().splitlines()[0]
                    title = str(step.get("name") or f"Run {command}")
                    for top, before in self._jobs(workflow):
                        yield Step(top, f"{before}{job.get('name') or key}", title)

    def _namers(self, target: str) -> Iterator[str]:
        """The files that name the target, workflows left out."""
        for where, text in self.texts.items():
            if (
                where in {target, "scripts/process_launches.json"}
                or where.startswith((WORKFLOWS, *LISTS))
                or where.endswith(IGNORES)
            ):
                continue
            if where.startswith(CI) and where.endswith(ACTIONS):
                steps = self._loaded(text).get("runs", {}).get("steps", [])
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
            named[path] = []
            for where in self._namers(path):
                if not where.startswith(CI) and not where.endswith(SCRIPTS):
                    return Held(target, NAMED.format(by=first[path] or where))
                named[path].append(where)
                if where not in first:
                    first[where] = first[path] or where
                    waiting.append(where)
            steps[path] = {step for workflow in self._workflows for step in self._steps(path, workflow)}
        started = {path for path, found in steps.items() if found}
        while more := {path for path, by in named.items() if path not in started and started & set(by)}:
            started |= more
        if loose := sorted(set(named) - started - {target}):
            return Held(target, NAMED.format(by=first[loose[0]]))
        found = frozenset(step for path in self._starters(target, named) for step in steps[path])
        return found or Held(target, UNSTARTED)

    def _starters(self, target: str, named: Mapping[str, list[str]]) -> set[str]:
        """The target and the files that start it, straight or through one another, not those that only read it."""
        found: set[str] = set()
        waiting = [target]
        while waiting:
            path = waiting.pop()
            found.add(path)
            waiting += [
                where
                for where in named[path]
                if where not in found
                and (not where.endswith(".sh") or self.names(path, where, self._started(self.texts[where])))
            ]
        return found


def _tree(repo: str, sha: str, paths: frozenset[str]) -> Tree:
    content = merge_queue.READER.download(f"repos/{repo}/tarball/{sha}", deadline=nearest(Deadline.after(READ_S)))
    try:
        texts, packed = _texts(content, paths)
    except (tarfile.TarError, EOFError, zlib.error) as exc:
        raise store.SwarmError(f"GitHub sent a broken archive of {sha}: {exc}") from exc
    if not paths <= packed:
        raise store.SwarmError(f"the archive GitHub sent of {sha} lacks {min(paths - packed)}")
    return Tree(paths, texts)


def _texts(content: bytes, paths: frozenset[str]) -> tuple[dict[str, str], set[str]]:
    """The text of each file of an archive that can start something, and every path the archive holds."""
    texts: dict[str, str] = {}
    packed: set[str] = set()
    expanded = 0
    with tarfile.open(fileobj=io.BytesIO(content)) as archive:  # NOSONAR
        for count, entry in enumerate(archive):
            expanded += entry.size
            if count > FILES or expanded > TREE_BYTES:
                raise store.SwarmError("the archive is larger than this rule reads")
            path = entry.name.partition("/")[2]
            packed.add(path)
            wanted = path in paths and (path.startswith(CI) or done_gate.visible(path))
            held = archive.extractfile(entry) if wanted and entry.isfile() else None
            if held is not None:
                texts[path] = held.read(TEXT_BYTES).decode(errors="replace")
    return texts, packed


def _written(repo: str, path: str, ref: str, read: Callable[[str], Any]) -> dict[Any, Any]:
    """A workflow as it stood at a commit, empty when it was no YAML."""
    answer = read(f"repos/{repo}/contents/{quote(path)}?ref={quote(ref, safe='')}")
    return _load(base64.b64decode(answer["content"]).decode())


def _judged(repo: str, sha: str, scripts: list[str], edits: list[Edit], read: Callable[[str], Any]) -> Placed | Held:
    listed = read(f"repos/{repo}/git/trees/{sha}?recursive=1")
    if listed["truncated"]:
        return Held(
            [*scripts, *(edit.path for edit in edits)][0], "its commit holds more files than GitHub lists at once"
        )
    paths = frozenset(row["path"] for row in listed["tree"] if row["type"] == "blob")
    if absent := [script for script in scripts if script not in paths]:
        return Held(absent[0], UNSTARTED)
    tree = _tree(repo, sha, paths)
    placed: Placed = {}
    for script in scripts:
        found = tree.place(script)
        if isinstance(found, Held):
            return found
        placed[script] = found
    for edit in edits:
        if edit.path not in paths:
            continue
        if is_action(edit.path):
            shown = tree.used(edit.path)
        else:
            old = _written(repo, edit.before, f"{edit.commit}^", read) if edit.before else {}
            shown = tree.changed(edit.path, old, _written(repo, edit.path, edit.commit, read))
        if isinstance(shown, Held):
            return shown
        placed |= shown
    return placed


def _packed(found: Placed | Held) -> str:
    if isinstance(found, Held):
        return json.dumps({"held": found})
    return json.dumps({"placed": {path: sorted(steps) for path, steps in found.items()}})


def _unpacked(kept: str | bytes) -> Placed | Held:
    answer = json.loads(kept)
    if "held" in answer:
        return Held(*answer["held"])
    return {path: frozenset(Step(*step) for step in steps) for path, steps in answer["placed"].items()}


def place(
    repo: str, sha: str, scripts: set[str], read: Callable[[str], Any], edits: Iterable[Edit] = ()
) -> Placed | Held:
    """The steps that start each script in the tree of the commit and the jobs each edit changed or runs in, or the
    first file that keeps its check. The answer is read from GitHub once and kept in the swarm store; a read that
    failed raises and keeps nothing."""
    asked, changes = sorted(scripts), sorted(edits)
    named = sha256("\n".join([*asked, *map(json.dumps, changes)]).encode()).hexdigest()
    key, client = f"{store.PREFIX}:ci-only-sources:{JUDGE}:{repo}:{sha}:{named}", store.shared_client()
    if client is not None:
        with contextlib.suppress(*store.store_errors()):
            if (kept := client.get(key)) is not None:
                return _unpacked(kept)
    found = _judged(repo, sha, asked, changes, read)
    if client is not None:
        with contextlib.suppress(*store.store_errors()):
            client.set(key, _packed(found), ex=KEPT_S)
    return found
