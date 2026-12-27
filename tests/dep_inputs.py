"""Record the repository files each test opens and whether it starts a process the tracer cannot follow.

Loaded with `-p tests.dep_inputs`; idle unless DEP_INPUTS_DIR names the folder for one JSON line per test.
"""

import ast
import hashlib
import importlib.util
import json
import linecache
import os
import stat
import sys
import sysconfig
import tempfile
import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager, nullcontext, suppress
from functools import cache, partial
from itertools import islice
from pathlib import Path
from types import FrameType
from typing import Any

import pytest

from tests.dep_child import (
    HELPERS,
    LISTINGS,
    RECORDERS,
    RUNNING,
    TRACE,
    digesting,
    entries,
    extending,
    placed,
    recording,
    started,
    unfollowed,
)
from tests.dep_git import untraced
from tests.dep_strace import SUFFIX, Trace, attached, finished, quiet, target, tracer

ESCAPES = {"subprocess.Popen", "os.posix_spawn", "os.system", "os.exec", "os.spawn", "os.fork", "os.forkpty"}
SKIPPED = (
    ".git/",
    ".venv/",
    ".playwright/",
    ".pytest_cache/",
    "pytest-cache-files-",
    "node_modules/",
    ".hypothesis/",
    "__editable__.",
)
TRACED = ".git-trace"
WRITTEN = {"durations.json", "reused.json", ".hypothesis"}
TESTS = "tests/"
TREES = ("hooks", "scripts", "tests")
LOADERS = (
    "<frozen importlib",
    f"{os.sep}importlib{os.sep}",
    f"{os.sep}_pytest{os.sep}assertion{os.sep}",
    "linecache.py",
)
Reason = tuple[str, str, bool]
Waiting = tuple[str, str, bool, str]


def loading(frame: FrameType | None) -> bool:
    """Whether the code that opened a file, past pathlib and tokenize helpers, is an import, assertion rewriting or
    traceback source lookup rather than test code."""
    while frame is not None and frame.f_code.co_filename.endswith(HELPERS):
        frame = frame.f_back
    return frame is not None and any(loader in frame.f_code.co_filename for loader in LOADERS)


@cache
def calls(filename: str) -> dict[tuple[int | None, ...], ast.Call]:
    """Each call written in a file, by the position the interpreter reports while it runs."""
    try:
        tree = ast.parse("".join(linecache.getlines(filename)))
    except (SyntaxError, ValueError):
        return {}
    return {
        (node.lineno, node.end_lineno, node.col_offset, node.end_col_offset): node
        for node in ast.walk(tree)
        if isinstance(node, ast.Call)
    }


def spelled(name: object, frame: FrameType) -> bool:
    """Whether the call that runs in the frame has the asked name as a written argument, alone or before a further
    name. A call that cannot be found counts as computed."""
    position = next(islice(frame.f_code.co_positions(), frame.f_lasti // 2, None), ())
    call = calls(frame.f_code.co_filename).get(position)
    if call is None or not isinstance(name, str):
        return False
    written = [
        value.value
        for value in (*call.args, *(keyword.value for keyword in call.keywords))
        if isinstance(value, ast.Constant) and isinstance(value.value, str)
    ]
    return any(text == name or text.startswith((f"{name}.", f"{name}:")) for text in written)


def unmatched(tree: ast.AST) -> Iterator[ast.AST]:
    """The nodes of a tree, but for the text a call of the re module takes, which is matched and never run."""
    pending = [tree]
    while pending:
        node = pending.pop()
        yield node
        called = node.func if isinstance(node, ast.Call) else None
        pattern = isinstance(called, ast.Attribute) and isinstance(called.value, ast.Name) and called.value.id == "re"
        pending.extend(
            child for child in ast.iter_child_nodes(node) if not (pattern and isinstance(child, ast.Constant))
        )


def handing_on(tree: ast.AST) -> set[ast.AST]:
    """The mentions of the import function in code that only wraps it: a name holds it for nothing but a call that hands
    on, whole and unread, the arguments of the function around it, and that function is named once, where setattr puts
    it in place. Such a wrapper asks for no module of its own."""
    nodes = list(ast.walk(tree))
    names = [node for node in nodes if isinstance(node, ast.Name)]
    placed_by: dict[str, ast.Call] = {}
    for node in nodes:
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "setattr":
            first, wrapper = [ast.unparse(part) for part in node.args[:2]], ast.unparse(node.args[-1])
            if first == ["builtins", "'__import__'"] and [name.id for name in names].count(wrapper) == 1:
                placed_by[wrapper] = node
    passed: set[ast.AST] = set()
    found: set[ast.AST] = set()
    for function in nodes:
        if not isinstance(function, ast.FunctionDef) or function.name not in placed_by:
            continue
        given = [part.arg for part in (function.args.vararg, function.args.kwarg) if part]
        inside = list(ast.walk(function))
        used = [node.id for node in inside if isinstance(node, ast.Name)]
        calls = [
            node.func
            for node in inside
            if len(given) == 2
            and isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and ast.unparse(node) == f"{node.func.id}(*{given[0]}, **{given[1]})"
        ]
        if calls and all(used.count(name) == 1 for name in given):
            passed.update(calls)
            install = placed_by[function.name]
            found.update((install, *install.args[:2]))
    for node in nodes:
        if isinstance(node, ast.Assign) and ast.unparse(node.value) == "builtins.__import__":
            held = [name for name in names if name.id == ast.unparse(node.targets[0]) and name is not node.targets[0]]
            if len(node.targets) == 1 and held and all(name in passed for name in held):
                found.update(ast.walk(node.value))
    if found:
        found.update(node for node in nodes if isinstance(node, ast.alias) and node.name == "builtins")
    return found


def dynamic_importer(text: str) -> bool:
    if "__import__" not in text:
        return False
    tree = ast.parse(text)
    wrapped = handing_on(tree)
    return any(
        isinstance(node, ast.Name)
        and node.id in {"__import__", "builtins", "__builtins__"}
        or isinstance(node, ast.Attribute)
        and node.attr == "__import__"
        or isinstance(node, ast.alias)
        and node.name in {"__import__", "builtins"}
        or isinstance(node, (ast.Call, ast.Subscript))
        and any(
            isinstance(part, ast.Constant) and isinstance(part.value, str) and "__import__" in part.value
            for part in unmatched(node)
        )
        for node in unmatched(tree)
        if node not in wrapped
    )


def plugin_names(text: str) -> set[str]:
    """The modules a source names in pytest_plugins, which pytest loads without an import statement."""
    if "pytest_plugins" not in text:
        return set()
    return {
        part.value
        for node in ast.walk(ast.parse(text))
        if isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign))
        and any(isinstance(part, ast.Name) and part.id == "pytest_plugins" for part in ast.walk(node))
        for part in ast.walk(node)
        if isinstance(part, ast.Constant) and isinstance(part.value, str)
    }


def read_path(path: str | bytes) -> str | None:
    decoded = os.fsdecode(path)
    if os.path.basename(decoded).startswith("<") and decoded.endswith(">"):
        return None
    try:
        return os.path.abspath(decoded)
    except OSError:
        return None


def outside(name: str) -> bool:
    """Whether a repository file is Python in a folder beside the trees, which no coverage and no list of the files
    under tests tells."""
    return name.endswith(".py") and "/" in name and not name.startswith((*(f"{tree}/" for tree in TREES), "."))


def answered(name: str, root: str) -> bool:
    """Whether something loaded holds what an import names: the module itself, a value of its package, or for a name
    outside the trees of the repository the standard library or an installed package."""
    top, parent = name.partition(".")[0], name.rpartition(".")[0]
    if top not in TREES and top in sys.modules:
        first = sys.modules[top]
        homes = [str(home) for home in (getattr(first, "__file__", None), *getattr(first, "__path__", ()))]
        if not any(home.startswith(root) and not home[len(root) :].startswith(SKIPPED) for home in homes):
            return True
    held = getattr(sys.modules.get(parent), "__dict__", {})
    return top in sys.stdlib_module_names or sys.modules.get(name) is not None or name.rpartition(".")[2] in held


class DepInputs:
    def __init__(self, folder: Path, root: Path) -> None:
        self.folder = folder
        self.root = str(root) + os.sep
        self.stat = os.stat
        extra = os.environ.get("DEP_INPUTS_ROOT")
        self.roots = (self.root,) + ((str(Path(extra).resolve()) + os.sep,) if extra else ())
        self.places = self.roots + tuple(os.path.join(os.path.realpath(path), "") for path in self.roots)
        self.fixture_reads = {}
        self.fixture_inputs = {}
        self.shared = [set(), set()]
        self.current = self.shared
        self.tests = {}
        self.collections = {}
        self.fixtures = {}
        self.setting_up = []
        self.escaping = {}
        self.children = folder / "children"
        self.hint = "DEP_INPUTS_LOG_" + hashlib.sha256(str(self.children).encode()).hexdigest()[:16]
        self.child_log = self.children / f"{os.getpid()}-shared"
        self.registered_log: Path | None = None
        self.metadata_patches = pytest.MonkeyPatch()
        self.logs = {}
        self.starts: dict[str, list[tuple]] = {}
        self.trees: dict[str, tuple[tuple[int, ...], tuple[str, ...]]] = {}
        self.finished = folder / "finished" / f"{os.getpid()}.jsonl"
        self.own = str(folder) + os.sep
        self.shared_key = None
        self.shared_files = {}
        self.collecting = None
        self.loose = set()
        self.parsed = {}
        self.closures = {}
        self.imports: dict[str, set[str]] = {}
        self.testing: str | None = None
        self.placed: dict[str, tuple[int, set[str], dict[str, tuple[str, ...]]]] = {}
        self.preloaded: set[str] = set()
        self.loaded: dict[str, tuple[tuple[int, str | None, int], list[str], list[str]]] = {}
        self.named: dict[str, set[str]] = {}
        self.marked: dict[str, set[Reason]] = {}
        machine = (sys.prefix, sys.base_prefix, *sysconfig.get_paths().values(), tempfile.gettempdir())
        self.machine = tuple(
            {f"{path.rstrip(os.sep)}{os.sep}" for found in machine for path in (found, os.path.realpath(found))}
        ) + ("/proc/", "/sys/", "/dev/")

    def observe_loads(self) -> None:
        import importlib.metadata
        import importlib.util
        import runpy
        from functools import wraps
        from typing import Any

        def follow(owner: Any, name: str) -> Any:
            original = getattr(owner, name)

            @wraps(original)
            def load(*args: Any, **options: Any) -> Any:
                wanted = args[0] if args else options.get("name")
                self.load(sys._getframe(1), wanted, name == "import_module", options.get("package", args[-1:]))
                return original(*args, **options)

            self.metadata_patches.setattr(owner, name, load)
            return original

        for owner, name in (
            (importlib, "reload"),
            (importlib.util, "spec_from_file_location"),
            (runpy, "run_module"),
            (runpy, "run_path"),
        ):
            follow(owner, name)
        original = follow(importlib, "import_module")
        for module in list(sys.modules.values()):
            if getattr(module, "__dict__", {}).get("import_module") is original:
                self.metadata_patches.setattr(module, "import_module", importlib.import_module)

    def load(self, frame: FrameType | None, name: object, by_name: bool, package: object) -> None:
        """Follow a module that repository code asks for by a name written in it, and mark any other load."""
        while frame is not None and not self.origin(frame, 1):
            if any(loader in frame.f_code.co_filename for loader in LOADERS[:1] + LOADERS[2:3]):
                return
            frame = frame.f_back
        if frame is None or self.current is self.shared and not self.collecting:
            return
        if not (by_name and spelled(name, frame)):
            self.mark("importlib", frame)
            return
        asked = str(name)
        if asked.startswith("."):
            base = package[0] if isinstance(package, tuple) and package else package
            asked = importlib.util.resolve_name(asked, str(base))
        parts = asked.split(".")
        self.named.setdefault(self.origin(frame), set()).update(
            ".".join(parts[:end]) for end in range(1, len(parts) + 1)
        )

    def mark(self, kind: str, frame: FrameType | None) -> None:
        """Mark the module whose top level code runs, for each of its importers, and the test that runs now."""
        origin = self.origin(frame)
        if not origin or self.current is self.shared and not self.collecting:
            return
        owner = self.importing(frame) or self.collecting and self.collecting.removeprefix(self.root)
        if owner:
            self.marked.setdefault(owner, set()).add((kind, origin, False))
        if not self.collecting:
            self.escape(self.current[1], kind, frame)

    def listed(self, path: object, frame: FrameType | None) -> None:
        """Record a repository folder whose entries the code reads, by its name and a closing separator, one listed
        through a descriptor by the name the system gives it, and mark a listing that has no name."""
        if isinstance(path, os.PathLike):
            path = os.fspath(path)
        if (
            loading(frame)
            or digesting(frame)
            or not self.origin(frame)
            or self.current is self.shared
            and not self.collecting
        ):
            return
        if isinstance(path, int):
            with suppress(OSError):
                path = placed("", path)
        if isinstance(path, (str, bytes)) or path is None:
            folder = os.path.join(os.path.abspath(os.fsdecode(path or ".")), "")
            if self.kept({folder}):
                self.record(folder, frame)
            return
        self.mark("listing", frame)

    def observe_metadata(self) -> None:
        from functools import partial

        for name in ("stat", "lstat", "access"):
            original = getattr(os, name)
            recorded = partial(self.metadata, original)
            self.metadata_patches.setattr(os, name, recorded)
            if original in os.supports_follow_symlinks:
                supported = os.supports_follow_symlinks | {recorded}
                self.metadata_patches.setattr(os, "supports_follow_symlinks", supported)
        opened = partial(self.opening, os.open)
        self.metadata_patches.setattr(os, "open", opened)
        self.metadata_patches.setattr(os, "supports_dir_fd", os.supports_dir_fd | {opened})

    def opening(self, operation: Callable[..., int], *args: Any, dir_fd: int | None = None, **options: Any) -> int:
        """Open a file as os.open does; its frame tells the audit hook the folder the path starts from."""
        return operation(*args, dir_fd=dir_fd, **options)

    def exists(self, path: str) -> bool:
        try:
            self.stat(path)
        except (OSError, ValueError):
            return False
        return True

    def observe_children(self) -> None:
        import inspect
        import subprocess
        from functools import wraps
        from typing import Any

        tracer()
        initialize = subprocess.Popen.__init__
        signature = inspect.signature(initialize)

        @wraps(initialize)
        def start(process: Any, *args: Any, **options: Any) -> None:
            owners = self.fixture_owners(sys._getframe(1))
            log = min(self.fixture_reads[owners[-1]][2]) if owners else self.child_log
            bound = signature.bind(process, *args, **options)
            supplied = bound.arguments.get("env")
            environment: dict[Any, Any] = dict(os.environ) if supplied is None else dict(supplied)
            binary = any(isinstance(key, bytes) for key in environment)
            environment.pop(self.hint, None)
            environment.pop(os.fsencode(self.hint), None)
            environment[os.fsencode(self.hint) if binary else self.hint] = os.fsencode(log) if binary else str(log)
            trace = os.fsencode(TRACE) if binary else TRACE
            if os.fsdecode(environment.get(trace, TRACED)).endswith(TRACED):
                environment[trace] = os.fsencode(f"{log}{TRACED}") if binary else f"{log}{TRACED}"
            bound.arguments["env"] = environment
            following: dict[str, Any] = {}
            if self.current is not self.shared or self.collecting:
                following = attached(bound.arguments, f"{log}.{uuid.uuid4().hex}{SUFFIX}")
            bound.arguments.update(following)
            with quiet() if following else nullcontext():
                initialize(*bound.args, **bound.kwargs)

        self.metadata_patches.setattr(subprocess.Popen, "__init__", start)

    def metadata(self, operation: Callable[..., object], path: object, *args: object, **options: object) -> object:
        source = isinstance(path, (str, bytes, os.PathLike)) and os.fsdecode(path).endswith((".py", ".pyc"))
        result = None
        try:
            result = operation(path, *args, **options)
        finally:
            if not (
                source
                and result is not None
                and result is not False
                or isinstance(result, os.stat_result)
                and stat.S_ISDIR(result.st_mode)
                and options.get("dir_fd") is None
            ):
                frame = sys._getframe(1)
                while frame is not None and frame.f_code.co_filename.endswith(
                    (*HELPERS, "genericpath.py", "posixpath.py", "<frozen genericpath>", "<frozen posixpath>")
                ):
                    frame = frame.f_back
                if (
                    frame is not None
                    and frame.f_globals is not globals()
                    and frame.f_globals is not attached.__globals__
                    and not frame.f_globals.get("__name__", "").startswith(("_pytest.", "coverage.", "pytest_cov."))
                ):
                    if options.get("dir_fd") is not None:
                        self.escape(self.current[1], "metadata.dir_fd", frame)
                    else:
                        self.read(path, None, frame, result is not None and result is not False)
        return result

    def site_file(self) -> Path:
        name = hashlib.sha256(str(self.children).encode()).hexdigest()[:16]
        return Path(sysconfig.get_path("purelib")) / f"agentihooks-dep-inputs-{name}.pth"

    def register(self, log: Path) -> None:
        if self.registered_log == log:
            return
        registration = self.children / str(os.getpid())
        staged = registration.with_suffix(".new")
        with staged.open("w") as stream:
            stream.write(str(log))
        staged.replace(registration)
        self.registered_log = log

    def follow_children(self) -> None:
        self.children.mkdir(parents=True, exist_ok=True)
        self.register(self.children / f"{os.getpid()}-shared")
        hook, children = str(Path(__file__).resolve().with_name("dep_child.py")), str(self.children)
        site = self.site_file()
        staged = site.with_suffix(f".{os.getpid()}")
        staged.write_text(
            f"import os, pathlib; os.path.isdir({children!r}) and exec(pathlib.Path({hook!r}).read_text(),"
            f" {{'__name__': 'dep_child', 'CHILDREN': {children!r}, 'PREFIXES': {(self.roots, self.machine)!r}}})\n"
        )
        staged.replace(site)

    def pytest_unconfigure(self, config: pytest.Config) -> None:
        self.metadata_patches.undo()
        (self.children / str(os.getpid())).unlink(missing_ok=True)
        if not any(path.name.isdigit() for path in self.children.iterdir()):
            self.site_file().unlink(missing_ok=True)

    def fold(self, log: str) -> None:
        """Move what each ended trace of a log tells into the log. One that ended without its last lines is lost."""
        starts = self.starts.get(log, [])
        for at, (kind, *told) in enumerate(starts):
            if kind != "trace":
                continue
            out, folder = told
            trace = finished(out, partial(Trace, folder, self.roots, self.machine, self.own), 1.0)
            if trace.whole:
                with open(log, "a", errors="surrogateescape") as lines:
                    lines.writelines(f"{line}\n" for line in trace.lines())
                starts[at] = "within", sorted(trace.pids)
                Path(out).unlink()
            elif not trace.runs:
                starts[at] = "lost", "strace:unended"

    def child_reads(self, log: Path) -> set[str]:
        self.fold(str(log))
        lines = log.read_text().splitlines() if log.is_file() else []
        return {line for line in lines if not line.startswith("(")}

    def unfollowed(self, log: str) -> tuple[str, ...]:
        """What keeps the processes a test started from being followed whole, each missing file they looked for by its
        name, asked again once the log, git's trace or the starts grew."""
        self.fold(log)
        starts, trace = self.starts.get(log, []), log + TRACED
        size = *(self.stat(path).st_size if self.exists(path) else 0 for path in (log, trace)), len(starts)
        known = self.trees.get(log)
        if known and known[0] == size:
            return known[1]
        found = [*starts, *entries(Path(log).read_text().splitlines() if size[0] else ())]
        absent = self.kept({entry[1] for entry in found if entry[0] == "missing"}).values()
        causes = tuple(f"read.failed:{path}" for path in sorted(set(absent) - WRITTEN))
        if not causes and (cause := unfollowed(found)):
            causes = (cause,)
        if not causes and (calls := [tuple(entry[1]) for entry in found if entry[0] == "git"]):
            cause = untraced(calls, Path(trace).read_text().splitlines() if size[1] else (), self.places)
            causes = (cause,) if cause else ()
        if causes != (RUNNING,):
            self.trees[log] = size, causes
        return causes

    def settled(self, reasons: set[Reason | Waiting], forget: bool = False) -> set[Reason]:
        """The marks that stand: each process that waited for the reports of its tree goes when they are whole. Forget
        drops the settled ones from the set given, so that a fixture many tests set up is asked about once."""
        found: set[Reason] = set()
        for reason in list(reasons):
            if len(reason) != 4:
                found.add(reason)
                continue
            causes = self.unfollowed(reason[3])
            marks = {(f"{reason[0]}:{cause}", reason[1], reason[2]) for cause in causes}
            found.update(marks)
            if forget and causes != (RUNNING,):
                reasons.discard(reason)
                reasons.update(marks)
        return found

    def importing(self, frame: FrameType | None) -> str | None:
        """The repository module, other than the one being collected, whose top level code runs innermost."""
        while frame is not None:
            name = frame.f_code.co_filename
            if frame.f_code.co_name == "<module>" and name.startswith(self.root):
                if name == self.collecting:
                    return None
                if not name[len(self.root) :].startswith(SKIPPED):
                    return name[len(self.root) :]
            frame = frame.f_back
        return None

    def origin(self, frame: FrameType | None, depth: int = -1) -> str:
        """The repository file whose code runs innermost, looking depth frames up or through all of them, or an empty
        name when no repository code is running."""
        while frame is not None and depth:
            name = frame.f_code.co_filename
            inside = name.startswith(self.root) and name != __file__
            if inside and not name[len(self.root) :].startswith(SKIPPED):
                return name[len(self.root) :]
            frame, depth = frame.f_back, depth - 1
        return ""

    def audit(self, event: str, args: tuple) -> None:
        if event == "open":
            path, frame, folder = args[0], sys._getframe(1), None
            while frame and frame.f_code.co_name == "opening" and frame.f_globals.get("__name__") in RECORDERS:
                frame, folder = frame.f_back, frame.f_locals["dir_fd"]
            if folder is not None:
                with suppress(OSError):
                    path = placed(path, folder)
            self.read(path, args[1], frame)
        elif event == "exec":
            self.ran(args[0].co_filename)
        elif event in LISTINGS:
            self.listed(args[0], sys._getframe(1))
        elif event in ESCAPES and (self.current is not self.shared or self.collecting):
            self.escape(self.current[1], event, sys._getframe(1), args)

    def read(self, path: object, mode: object, frame: FrameType | None, available: bool | None = None) -> None:
        test = self.current
        if isinstance(path, os.PathLike):
            path = os.fspath(path)
        if isinstance(path, (str, bytes)) and (mode is None or not set(str(mode)) & set("wax")):
            opened = read_path(path)
            if opened is None or opened.startswith(self.own) or recording(frame) or digesting(frame):
                return
            if (
                opened.endswith((".py", ".pyc")) or os.path.basename(opened).startswith("<") and opened.endswith(">")
            ) and loading(frame):
                return
            if (
                opened.startswith(self.roots)
                and (available is False or available is None and not self.exists(opened))
                and (missing := self.kept({opened}))
                and not WRITTEN.issuperset(missing.values())
                and not extending(frame)
            ):
                self.escape(test[1], f"read.failed:{next(iter(missing.values()))}", frame)
            if available is None and not opened.startswith(self.roots + self.machine) and self.file(opened):
                self.mark("read.outside", frame)
            if opened.endswith(".py") and test is self.shared and not self.lies_outside(opened):
                return
            self.record(opened, frame)

    def ran(self, filename: str) -> None:
        """Count a file outside the trees whose code runs as an import of the module that is collected or tested, since
        it can leave sys.modules before the imports are followed."""
        owner = self.collecting or self.testing
        if owner and filename.startswith(self.root) and outside(relative := filename[len(self.root) :]):
            self.imports.setdefault(owner.removeprefix(self.root), set()).add(relative)

    def lies_outside(self, opened: str) -> bool:
        return any(map(outside, self.kept({opened}).values()))

    def record(self, opened: str, frame: FrameType | None) -> None:
        """Count a path as an input of the module whose top level code reads it, or of the test or fixture that runs."""
        owner = None
        if opened.startswith(self.roots) and (not opened.endswith((".py", ".pyc")) or self.lies_outside(opened)):
            owner = self.importing(frame)
        if owner is not None:
            self.collections.setdefault(owner, [set(), set()])[0].add(opened)
            if self.collecting:
                return
        self.fixture_read(opened, frame, self.current[0])
        if self.collecting:
            self.loose.add(opened)

    def fixture_read(self, opened: str, frame: FrameType | None, reads: set[str]) -> None:
        owners = self.fixture_owners(frame) if opened.startswith(self.roots) else []
        if not owners:
            reads.add(opened)
        for fixture in owners:
            self.fixture_reads[fixture][0].add(opened)

    def fixture_owners(self, frame: FrameType | None) -> list[pytest.FixtureDef[object]]:
        found = list(self.setting_up)
        while frame is not None:
            if frame.f_code.co_name == "finish" and frame.f_code.co_filename.endswith(
                f"{os.sep}_pytest{os.sep}fixtures.py"
            ):
                fixture = frame.f_locals.get("self")
                if fixture in self.fixture_reads:
                    found.append(fixture)
            frame = frame.f_back
        return found

    def child_destination(self, event: str, args: tuple) -> Path:
        if not args or event not in {"subprocess.Popen", "os.posix_spawn"}:
            return self.child_log
        environment = args[-1]
        hint = (
            os.environ.get(self.hint)
            if environment is None
            else environment.get(self.hint) or environment.get(os.fsencode(self.hint))
        )
        if not isinstance(hint, (str, bytes)):
            return self.child_log
        path = Path(os.fsdecode(hint))
        return path if path.parent == self.children else self.child_log

    def escape(self, reasons: set[Reason | Waiting], event: str, frame: FrameType | None, args: tuple = ()) -> None:
        owners = self.fixture_owners(frame)
        reason = (event, self.origin(frame), any(fixture.scope != "function" for fixture in owners))
        if event.startswith(("subprocess.", "os.")):
            log = self.child_destination(event, args)
            for fixture in owners:
                self.fixture_reads[fixture][2].add(log)
            if event == "subprocess.Popen" and args:
                try:
                    out = target(frame)
                    folder = os.path.join(os.getcwd(), os.fsdecode(args[2] or ""))
                    start = ("trace", out, folder) if out else started(args, frame, self.roots)
                except (OSError, TypeError, ValueError):
                    start = ("lost", event)
                self.starts.setdefault(str(log), []).append(start)
                reason = (*reason, str(log))
        if not owners:
            reasons.add(reason)
        for fixture in owners:
            self.fixture_reads[fixture][1].add(reason)
        for fixture in self.setting_up:
            self.escaping.setdefault(fixture.argname, set()).add(reason)

    @pytest.hookimpl(hookwrapper=True)
    def pytest_make_collect_report(self, collector: pytest.Collector) -> Iterator[None]:
        if not isinstance(collector, pytest.Module):
            yield
            return
        previous = self.current
        collected = self.collections.setdefault(collector.nodeid, [set(), set()])
        imported = set(sys.modules)
        self.current = collected
        self.collecting, self.loose = str(collector.path), set()
        try:
            yield
        finally:
            previous[0].update(
                path
                for path in self.loose
                if not path.startswith(self.root + ".github/workflows/") and not path.endswith(".py")
            )
            self.collecting = None
            self.current = previous
            for name in set(sys.modules) - imported:
                filename = getattr(sys.modules[name], "__file__", "") or ""
                if filename.startswith(self.root) and filename.endswith(".py"):
                    found = self.collections.setdefault(filename[len(self.root) :], [set(), set()])
                    found[1].update(collected[1])

    def pytest_collection_finish(self, session: pytest.Session) -> None:
        imports = {}
        for path in self.collections:
            imports[path], dynamic = self.module_imports(path)
            self.collections[path][1].update(dynamic)
        for _ in self.collections:
            before = sum(len(found[0]) + len(found[1]) for found in self.collections.values())
            for path, names in imports.items():
                found = self.collections[path]
                for name in names & self.collections.keys():
                    dependency = self.collections[name]
                    found[0].update(dependency[0])
                    found[1].update(dependency[1])
            if before == sum(len(found[0]) + len(found[1]) for found in self.collections.values()):
                break

    def module_imports(self, path: str) -> tuple[set[str], set[Reason]]:
        """Repository files a module's imports and parent packages load now, with those outside the trees that its
        imports name on disk, since a module can leave sys.modules while its importer keeps it, and a reason for each
        way it imports by name."""
        if path not in self.parsed:
            from scripts.ci_mutation.scope import imported_names

            with self.aside():
                text = (Path(self.root) / path).read_text()
            names = imported_names(text, Path(path).parent.parts)
            parts = [name.split(".") for name in names]
            named = {".".join(part[:end]) for part in parts for end in range(1, len(part) + 1)}
            places = {name.replace(".", "/") for name in named | plugin_names(text)}
            files = {file for place in places for file in (f"{place}.py", f"{place}/__init__.py")}
            self.parsed[path] = (
                named,
                {("__import__", path, False)} if dynamic_importer(text) else set(),
                {file for file in files if outside(file) and self.file(self.root + file)},
            )
        names, dynamic, held = self.parsed[path]
        names, dynamic = names | self.named.get(path, set()), dynamic | self.marked.get(path, set())
        filenames = {getattr(sys.modules.get(name), "__file__", "") or "" for name in names}
        found = held | {name[len(self.root) :] for name in filenames if name.startswith(self.root)}
        return {name for name in found if not name.startswith(SKIPPED)}, dynamic

    def closure(self, path: str) -> tuple[set[str], set[Reason]]:
        """The collection reads of a module and of every repository module it reaches through the modules loaded now.
        What it reaches outside the trees is kept as its imports."""
        followed = sum(map(len, (*self.named.values(), *self.marked.values())))
        loaded = len(sys.modules), next(reversed(sys.modules), None), followed
        cached = self.closures.get(path)
        if cached and cached[0] == loaded:
            return cached[1]
        conftests = {
            (parent / "conftest.py").as_posix()
            for parent in Path(path).parents
            if (Path(self.root) / parent / "conftest.py").is_file()
        }
        starts = {path} | conftests
        reads, escapes, pending, seen = set(), set(), list(starts), set(starts)
        while pending:
            current = pending.pop()
            found = self.collections.get(current, [set(), set()])
            reads.update(found[0])
            names, dynamic = self.module_imports(current) if (Path(self.root) / current).is_file() else (set(), set())
            escapes.update(found[1], dynamic)
            pending.extend(names - seen)
            seen.update(names)
        self.imports.setdefault(path, set()).update(filter(outside, seen))
        self.closures[path] = loaded, (reads, escapes)
        return reads, escapes

    def under_tests(self) -> set[str]:
        """The files under tests that the modules loaded now come from."""
        filenames = {getattr(module, "__file__", "") or "" for module in list(sys.modules.values())}
        return {name[len(self.root) :] for name in filenames if name.startswith(self.root + TESTS)}

    def helpers(self, path: str) -> set[str]:
        """The files under tests that a module's imports and plugins name. Each name is also looked for on disk, from
        the root and beside the module, since a module can leave sys.modules while its importer keeps it. A source that
        does not parse loads none."""
        try:
            found = self.module_imports(path)[0]
            asked = self.named.get(path, set())
            cached = self.placed.get(path)
            if cached is None or cached[0] != len(asked):
                names = self.parsed[path][0] | asked | plugin_names((Path(self.root) / path).read_text())
                cached = self.placed[path] = len(asked), self.placed_files(path, names), self.missing(path, names)
        except (OSError, SyntaxError, ValueError):
            return set()
        return cached[1] | {name for name in found if name.startswith(TESTS) and self.file(self.root + name)}

    def placed_files(self, path: str, names: set[str]) -> set[str]:
        """The files under tests that hold a module of one of the names, from the root or beside the path."""
        places = {folder + name.replace(".", "/") for name in names for folder in ("", f"{os.path.dirname(path)}/")}
        files = {file for place in places for file in (f"{place}.py", f"{place}/__init__.py")}
        return {file for file in files if file.startswith(TESTS) and self.file(self.root + file)}

    def missing(self, path: str, names: set[str]) -> dict[str, tuple[str, ...]]:
        """The files that would hold a module of each name that has none: from the root for a name of the source trees
        or of tests, else beside the path. Nothing can lie below a module that is a file."""
        found: dict[str, tuple[str, ...]] = {}
        for name in names:
            parts = name.split(".")
            folder = "" if parts[0] in TREES else f"{os.path.dirname(path)}/"
            places = [folder + "/".join(parts[:end]) for end in range(1, len(parts) + 1)]
            files = f"{places[-1]}.py", f"{places[-1]}/__init__.py"
            held = (*(f"{place}.py" for place in places), files[1])
            if all(map(str.isidentifier, parts)) and not any(self.file(self.root + file) for file in held):
                found[name] = files
        return found

    def loads(self, path: str) -> tuple[list[str], list[str]]:
        """The files under tests that a test module loads: itself, its conftests and packages, the plugins of the
        command line and every one these reach. Beside them the files these name that are missing."""
        if not path.startswith(TESTS):
            return [], []
        followed = len(sys.modules), next(reversed(sys.modules), None), sum(map(len, self.named.values()))
        cached = self.loaded.get(path)
        if cached and cached[0] == followed:
            return cached[1:]
        beside = (
            (parent / name).as_posix() for parent in Path(path).parents for name in ("conftest.py", "__init__.py")
        )
        pending = [name for name in (path, *beside, *self.preloaded) if self.file(self.root + name)]
        seen = {name for name in pending if name.startswith(TESTS)}
        while pending:
            fresh = self.helpers(pending.pop()) - seen
            pending.extend(fresh)
            seen |= fresh
        asked = {found for at in seen & self.placed.keys() for found in self.placed[at][2].items()}
        absent = {file for name, files in asked if not answered(name, self.root) for file in files}
        self.loaded[path] = followed, sorted(seen), sorted(absent)
        return self.loaded[path][1:]

    @pytest.hookimpl(hookwrapper=True)
    def pytest_fixture_setup(
        self, fixturedef: pytest.FixtureDef[object], request: pytest.FixtureRequest
    ) -> Iterator[None]:
        self.fixture_reads[fixturedef] = (set(), set(), {self.children / f"{os.getpid()}-fixture-{uuid.uuid4().hex}"})
        self.setting_up.append(fixturedef)
        try:
            yield
        finally:
            self.setting_up.pop()

    @pytest.hookimpl(tryfirst=True)
    def pytest_runtest_makereport(self, item: pytest.Item) -> None:
        request = getattr(item, "_request", None)
        self.fixture_inputs[item.nodeid] = [
            self.fixture_reads[fixture]
            for fixture in getattr(request, "_fixture_defs", {}).values()
            if fixture in self.fixture_reads
        ]

    @pytest.hookimpl(hookwrapper=True)
    def pytest_runtest_protocol(self, item: pytest.Item, nextitem: pytest.Item | None) -> Iterator[None]:
        collected = self.collections.get(item.nodeid.split("::", 1)[0], [set(), set()])
        self.current = self.tests.setdefault(item.nodeid, [set(), set()])
        self.current[0].update(collected[0])
        self.current[1].update(collected[1])
        self.fixtures[item.nodeid] = set(getattr(item, "fixturenames", ()))
        log = self.logs.setdefault(item.nodeid, self.children / f"{os.getpid()}-{len(self.logs)}")
        self.child_log = log
        self.register(log)
        self.testing = item.nodeid.split("::", 1)[0]
        try:
            yield
        finally:
            self.testing = None
            self.child_log = self.children / f"{os.getpid()}-shared"
            self.register(self.child_log)
            test, self.current = self.current, self.shared
            reads, escapes = self.closure(item.nodeid.split("::", 1)[0])
            test[0].update(reads)
            test[1].update(escapes)
            self.finish(item.nodeid)

    @contextmanager
    def aside(self) -> Iterator[None]:
        """Keep what a plugin of the harness looks at for itself out of the record of the test that runs."""
        test, self.current = self.current, [set(), set()]
        try:
            yield
        finally:
            self.current = test

    def kept(self, opened: set[str]) -> dict[str, str]:
        kept = {}
        for full in opened:
            relative = next((full[len(root) :] for root in self.roots if full.startswith(root)), None)
            if relative is None:
                continue
            if relative.endswith(".pyc") or relative.startswith(SKIPPED) or "__pycache__" in relative:
                continue
            if not Path(full).is_relative_to(self.folder):
                kept[full] = relative or "./"
        return kept

    def file(self, path: str, checked: dict[str, bool] | None = None) -> bool:
        if checked is not None and path in checked:
            return checked[path]
        try:
            found = (stat.S_ISDIR if path.endswith(os.sep) else stat.S_ISREG)(self.stat(path).st_mode)
        except (OSError, ValueError):
            found = False
        if checked is not None:
            checked[path] = found
        return found

    def relative(self, opened: set[str], checked: dict[str, bool] | None = None) -> list[str]:
        return sorted({relative for full, relative in self.kept(opened).items() if self.file(full, checked)})

    def line(self, test: str, shared: set[str], checked: dict[str, bool] | None = None) -> str:
        opened, reasons = self.tests[test]
        fixtures = self.fixture_inputs.get(test, ())
        reasons = self.settled(reasons.union(self.shared[1], *(fixture[1] for fixture in fixtures))).union(
            *(self.settled(self.escaping[fixture], True) for fixture in self.fixtures[test] & self.escaping.keys())
        )
        logs = [self.logs[test]] if test in self.logs else []
        opened = opened.union(
            *(self.child_reads(log) for log in logs),
            *(fixture[0].union(*(self.child_reads(log) for log in fixture[2])) for fixture in fixtures),
        )
        found = {"test": test, "files": sorted(shared.union(self.relative(opened, checked))), "escapes": bool(reasons)}
        module = test.split("::", 1)[0]
        loaded, absent = self.loads(module)
        if loaded:
            found["loaded"], found["imports"] = loaded, sorted(self.imports.get(module, ()))
        if absent:
            found["absent"] = absent
        return json.dumps({**found, "reasons": sorted(reasons)} if reasons else found)

    def shared_relative(self) -> set[str]:
        log = self.children / f"{os.getpid()}-shared"
        self.fold(str(log))
        try:
            size = log.stat().st_size
        except FileNotFoundError:
            size = 0
        if (len(self.shared[0]), size) != self.shared_key:
            self.shared_key = (len(self.shared[0]), size)
            self.shared_files = self.kept(self.shared[0] | self.child_reads(log))
        # A shared path read before its file existed counts once the file appears, as it does at session end.
        return {relative for full, relative in self.shared_files.items() if self.file(full)}

    def finish(self, test: str) -> None:
        self.tests[test][0].update(self.child_reads(self.logs[test]))
        self.finished.parent.mkdir(parents=True, exist_ok=True)
        with self.finished.open("a") as finished:
            finished.write(self.line(test, self.shared_relative()) + "\n")

    def pytest_sessionfinish(self, session: pytest.Session | None) -> None:
        if not self.tests:
            return
        self.folder.mkdir(parents=True, exist_ok=True)
        checked: dict[str, bool] = {}
        shared = set(self.relative(self.shared[0] | self.child_reads(self.children / f"{os.getpid()}-shared"), checked))
        for test, log in self.logs.items():
            self.tests[test][0].update(self.child_reads(log))
        lines = [self.line(test, shared, checked) for test in self.tests]
        (self.folder / f"{uuid.uuid4().hex}.jsonl").write_text("".join(line + "\n" for line in lines))
        for log, starts in self.starts.items():
            for left in (log + TRACED, *(told[0] for kind, *told in starts if kind == "trace")):
                Path(left).unlink(missing_ok=True)


def pytest_configure(config: pytest.Config) -> None:
    folder = os.environ.get("DEP_INPUTS_DIR")
    controller = not hasattr(config, "workerinput") and config.getoption("dist", "no") != "no"
    if not folder or controller or config.pluginmanager.hasplugin("dep-inputs"):
        return
    plugin = DepInputs(Path(os.path.abspath(folder)), config.rootpath)
    sys.addaudithook(plugin.audit)
    plugin.follow_children()
    plugin.observe_metadata()
    plugin.observe_children()
    plugin.observe_loads()
    config.pluginmanager.register(plugin, "dep-inputs")


@pytest.hookimpl(hookwrapper=True, tryfirst=True)
def pytest_load_initial_conftests(early_config: pytest.Config) -> Iterator[None]:
    pytest_configure(early_config)
    plugin = early_config.pluginmanager.getplugin("dep-inputs")
    if isinstance(plugin, DepInputs):
        plugin.collecting = "initial"
        plugin.preloaded = plugin.under_tests()
    try:
        yield
    finally:
        if isinstance(plugin, DepInputs):
            plugin.collecting = None
