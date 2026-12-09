"""Record the repository files each test opens and whether it starts a process the tracer cannot follow.

Loaded with `-p tests.dep_inputs`; idle unless DEP_INPUTS_DIR names the folder for one JSON line per test.
"""

import ast
import hashlib
import json
import os
import stat
import sys
import sysconfig
import uuid
from collections.abc import Callable, Iterator
from pathlib import Path
from types import FrameType

import pytest

ESCAPES = {"subprocess.Popen", "os.posix_spawn", "os.system", "os.exec", "os.spawn", "os.fork", "os.forkpty"}
SKIPPED = (".git/", ".venv/", ".playwright/", ".pytest_cache/", "pytest-cache-files-", "node_modules/")
HELPERS = (f"{os.sep}pathlib.py", f"{os.sep}tokenize.py")
LOADERS = (
    "<frozen importlib",
    f"{os.sep}importlib{os.sep}",
    f"{os.sep}_pytest{os.sep}assertion{os.sep}",
    "linecache.py",
)
DIGEST = f"{os.sep}scripts{os.sep}swarm_ledger{os.sep}server_code.py"
Reason = tuple[str, str, bool]


def loading(frame: FrameType | None) -> bool:
    """Whether the code that opened a file, past pathlib and tokenize helpers, is an import, assertion rewriting or
    traceback source lookup rather than test code."""
    while frame is not None and frame.f_code.co_filename.endswith(HELPERS):
        frame = frame.f_back
    return frame is not None and any(loader in frame.f_code.co_filename for loader in LOADERS)


def digesting(frame: FrameType | None) -> bool:
    """Whether the code that opened a file, past pathlib and tokenize helpers, is the ledger server code digest."""
    while frame is not None and frame.f_code.co_filename.endswith(HELPERS):
        frame = frame.f_back
    return frame is not None and frame.f_code.co_filename.endswith(DIGEST)


def dynamic_importer(text: str) -> bool:
    if "__import__" not in text:
        return False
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
            for part in ast.walk(node)
        )
        for node in ast.walk(ast.parse(text))
    )


def read_path(path: str | bytes) -> str | None:
    decoded = os.fsdecode(path)
    if os.path.basename(decoded).startswith("<frozen ") and decoded.endswith(">"):
        return None
    try:
        return os.path.abspath(decoded)
    except OSError:
        return None


class DepInputs:
    def __init__(self, folder: Path, root: Path) -> None:
        self.folder = folder
        self.root = str(root) + os.sep
        self.stat = os.stat
        extra = os.environ.get("DEP_INPUTS_ROOT")
        self.roots = (self.root,) + ((str(Path(extra).resolve()) + os.sep,) if extra else ())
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
        self.commands = {}
        self.native_traces = {}
        self.native_processes = {}
        self.native_arguments = {}
        self.native_read_cache = {}
        self.collection_commands = {}
        self.finished = folder / "finished" / f"{os.getpid()}.jsonl"
        self.own = str(folder) + os.sep
        self.shared_key = None
        self.shared_files = {}
        self.collecting = None
        self.loose = set()
        self.parsed = {}
        self.closures = {}

    def observe_metadata(self) -> None:
        from functools import partial

        for name in ("stat", "lstat", "access"):
            self.metadata_patches.setattr(os, name, partial(self.metadata, getattr(os, name)))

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
            if os.environ.get("DEP_INPUTS_NATIVE_TRACED"):
                environment["DEP_INPUTS_NATIVE_TRACED"] = "1"
            environment.pop(self.hint, None)
            environment.pop(os.fsencode(self.hint), None)
            environment[os.fsencode(self.hint) if binary else self.hint] = os.fsencode(log) if binary else str(log)
            bound.arguments["env"] = environment
            original = bound.arguments.get("args")
            directory = Path(bound.arguments.get("cwd") or os.getcwd())
            self.native_probe(bound.arguments, log)
            wrapped = bound.arguments.get("args")
            trace = None
            if isinstance(wrapped, (list, tuple)) and wrapped is not original:
                trace = Path(wrapped[wrapped.index("-o") + 1])
                self.native_arguments[str(trace)] = original
            known = (
                isinstance(original, (list, tuple)) and original and os.path.basename(os.fsdecode(original[0])) == "git"
            )
            self.native_processes.setdefault(log, []).append((process, trace if known else None, directory))
            initialize(*bound.args, **bound.kwargs)

        self.metadata_patches.setattr(subprocess.Popen, "__init__", start)

    def native_probe(self, options: dict[str, object], log: Path) -> None:
        import shutil

        folder = os.environ.get("DEP_INPUTS_NATIVE_TRACE_REPORT")
        arguments = options.get("args")
        native_git = (
            isinstance(arguments, (list, tuple))
            and bool(arguments)
            and os.path.basename(os.fsdecode(arguments[0])) == "git"
        )
        if not folder and native_git:
            folder = str(self.folder / "native")
        arguments = options.get("args")
        if (
            not folder
            or os.environ.get("DEP_INPUTS_NATIVE_TRACED")
            or not isinstance(arguments, (list, tuple))
            or not arguments
            or options.get("shell")
            or options.get("executable") is not None
            or not (tracer := shutil.which("strace"))
        ):
            return
        environment = options.get("env")
        if isinstance(environment, dict):
            environment["DEP_INPUTS_NATIVE_TRACED"] = "1"
        destination = Path(folder)
        destination.mkdir(parents=True, exist_ok=True)
        trace = destination / f"{uuid.uuid4().hex}.trace"
        command = self.command("subprocess.Popen", (arguments[0], arguments, options.get("cwd"), {}))
        trace.with_suffix(".json").write_text(json.dumps({"command": command, "owner": log.name}))
        self.native_traces.setdefault(log, set()).add(str(trace))
        options["args"] = [
            tracer,
            "-f",
            "-qq",
            "-yy",
            "-s",
            "4096",
            "-e",
            "trace=%file,%process,%network,getdents64",
            "-o",
            str(trace),
            "--",
            *arguments,
        ]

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
            f" {{'__name__': 'dep_child', 'CHILDREN': {children!r}, 'ROOT': {self.root!r}}})\n"
        )
        staged.replace(site)

    def pytest_unconfigure(self, config: pytest.Config) -> None:
        self.metadata_patches.undo()
        (self.children / str(os.getpid())).unlink(missing_ok=True)
        if not any(path.name.isdigit() for path in self.children.iterdir()):
            self.site_file().unlink(missing_ok=True)

    def child_reads(self, log: Path) -> set[str]:
        return set(log.read_text().splitlines()) if log.is_file() else set()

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

    def origin(self, frame: FrameType | None) -> str:
        """The repository file whose code runs innermost, or an empty name when no repository code is running."""
        while frame is not None:
            name = frame.f_code.co_filename
            if name.startswith(self.root) and not name[len(self.root) :].startswith(SKIPPED):
                return name[len(self.root) :]
            frame = frame.f_back
        return ""

    def audit(self, event: str, args: tuple) -> None:
        if event == "open":
            self.read(args[0], args[1], sys._getframe(1))
        elif event in ESCAPES and (self.current is not self.shared or self.collecting):
            self.escape(self.current[1], event, sys._getframe(1), args)

    def read(self, path: object, mode: object, frame: FrameType | None, available: bool | None = None) -> None:
        test = self.current
        if isinstance(path, os.PathLike):
            path = os.fspath(path)
        if isinstance(path, (str, bytes)) and (mode is None or not set(str(mode)) & set("wax")):
            opened = read_path(path)
            if opened is None or opened.startswith(self.own) or digesting(frame):
                return
            if (
                opened.endswith((".py", ".pyc")) or os.path.basename(opened).startswith("<") and opened.endswith(">")
            ) and loading(frame):
                return
            if (
                opened.startswith(self.roots)
                and (available is False or available is None and not self.exists(opened))
                and (missing := self.kept({opened}))
            ):
                self.escape(test[1], f"read.failed:{next(iter(missing.values()))}", frame)
            if opened.endswith(".py") and test is self.shared:
                return
            owner = None
            if self.collecting and opened.startswith(self.roots) and not opened.endswith((".py", ".pyc")):
                owner = self.importing(frame)
            if owner is not None:
                self.collections.setdefault(owner, [set(), set()])[0].add(opened)
                return
            self.fixture_read(opened, frame, test[0])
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

    def command(self, event: str, args: tuple) -> tuple[str, str, tuple[str, ...], str]:
        known = {"git", "cat", "sh", "bash", "env", "uname", "which", "true", "false", "echo", "date"}
        words = {
            "ls-files",
            "rev-parse",
            "show",
            "diff",
            "status",
            "config",
            "log",
            "init",
            "add",
            "commit",
            "HEAD",
            "dev",
            "main",
            "--cached",
            "--others",
            "--exclude-standard",
            "--",
            "-z",
            "-c",
            "-m",
            "--name-only",
            "--show-toplevel",
            "--git-dir",
            "--is-inside-work-tree",
            "--verify",
            "--quiet",
            "--short",
            "--version",
            "--local",
            "--global",
            "--get",
            "--get-regexp",
            "--porcelain",
            "--untracked-files=no",
            "--no-ext-diff",
            "--no-renames",
            "--exit-code",
            "--stat",
            "--list",
        }
        executable, arguments, cwd = "<unknown>", (), "<unknown>"
        if event in {"subprocess.Popen", "os.posix_spawn"} and len(args) >= 3:
            raw = args[0]
            name = os.path.basename(os.fsdecode(raw)) if isinstance(raw, (str, bytes, os.PathLike)) else ""
            executable = "python" if name.startswith("python") else name if name in known else "<unknown>"
            argv = args[1]
            if isinstance(argv, (list, tuple)):
                arguments = tuple(
                    os.fsdecode(value)
                    if isinstance(value, (str, bytes)) and os.fsdecode(value) in words
                    else "<argument>"
                    for value in argv[1:25]
                ) + (("<truncated>",) if len(argv) > 25 else ())
            else:
                arguments = ("<opaque>",)
            directory = args[2] if event == "subprocess.Popen" else None
            if directory is None or isinstance(directory, (str, bytes, os.PathLike)):
                path = os.path.abspath(os.fsdecode(directory) if directory is not None else os.getcwd())
                cwd = "." if path + os.sep == self.root else "<outside>"
        return event, executable, arguments, cwd

    def escape(self, reasons: set[Reason], event: str, frame: FrameType | None, args: tuple = ()) -> None:
        if event == "subprocess.Popen" and len(args) >= 3 and isinstance(args[1], (list, tuple)):
            argv = args[1]
            if "-o" in argv and (original := self.native_arguments.get(str(argv[argv.index("-o") + 1]))):
                args = (original[0], original, *args[2:])
        owners = self.fixture_owners(frame)
        if event.startswith(("subprocess.", "os.")):
            log = self.child_destination(event, args)
            if not self.collecting:
                self.commands.setdefault(log, set()).add(self.command(event, args))
            for fixture in owners:
                self.fixture_reads[fixture][2].add(log)
        reason = (event, self.origin(frame), any(fixture.scope != "function" for fixture in owners))
        if self.collecting and event.startswith(("subprocess.", "os.")):
            self.collection_commands.setdefault(reason, set()).add(self.command(event, args))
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
        """Repository files a module's imports and parent packages load now, and a reason for each way it imports by
        name."""
        if path not in self.parsed:
            from scripts.ci_mutation.scope import imported_names

            text = (Path(self.root) / path).read_text()
            names = imported_names(text, Path(path).parent.parts)
            kinds = {
                "__import__": dynamic_importer(text),
                "importlib": any(name == "importlib" or name.startswith("importlib.") for name in names),
            }
            parts = [name.split(".") for name in names]
            self.parsed[path] = (
                {".".join(part[:end]) for part in parts for end in range(1, len(part) + 1)},
                {(kind, path, False) for kind, found in kinds.items() if found},
            )
        names, dynamic = self.parsed[path]
        filenames = {getattr(sys.modules.get(name), "__file__", "") or "" for name in names}
        found = {name[len(self.root) :] for name in filenames if name.startswith(self.root)}
        return {name for name in found if not name.startswith(SKIPPED)}, dynamic

    def closure(self, path: str) -> tuple[set[str], set[Reason]]:
        """The collection reads of a module and of every repository module it reaches through the modules loaded now."""
        loaded = len(sys.modules), next(reversed(sys.modules), None)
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
        self.closures[path] = loaded, (reads, escapes)
        return reads, escapes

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
        try:
            yield
        finally:
            self.child_log = self.children / f"{os.getpid()}-shared"
            self.register(self.child_log)
            test, self.current = self.current, self.shared
            reads, escapes = self.closure(item.nodeid.split("::", 1)[0])
            test[0].update(reads)
            test[1].update(escapes)
            self.finish(item.nodeid)

    def kept(self, opened: set[str]) -> dict[str, str]:
        kept = {}
        for full in opened:
            relative = next((full[len(root) :] for root in self.roots if full.startswith(root)), None)
            if relative is None:
                continue
            if relative.endswith(".pyc") or relative.startswith(SKIPPED) or "__pycache__" in relative:
                continue
            if not Path(full).is_relative_to(self.folder):
                kept[full] = relative
        return kept

    def relative(self, opened: set[str]) -> list[str]:
        return sorted({relative for full, relative in self.kept(opened).items() if os.path.isfile(full)})

    def native_inputs(self, logs: set[Path]) -> set[str] | None:
        from scripts.ci_mutation.native_reads import native_reads

        reads = set()
        for log in logs:
            children = self.native_processes.get(log, [])
            if self.commands.get(log) and not children:
                return None
            for process, trace, cwd in children:
                if trace is None or process.poll() is None:
                    return None
                if trace not in self.native_read_cache:
                    self.native_read_cache[trace] = native_reads(trace, cwd, self.roots, self.folder)
                found = self.native_read_cache[trace]
                if found is None:
                    return None
                reads.update(found)
        return reads

    def line(self, test: str, shared: set[str], include_commands: bool = False) -> str:
        opened, reasons = self.tests[test]
        fixtures = self.fixture_inputs.get(test, ())
        opened = opened.union(
            *(fixture[0].union(*(self.child_reads(log) for log in fixture[2])) for fixture in fixtures)
        )
        reasons = reasons.union(
            self.shared[1],
            *(fixture[1] for fixture in fixtures),
            *(self.escaping[fixture] for fixture in self.fixtures[test] & self.escaping.keys()),
        )
        logs = {self.children / f"{os.getpid()}-shared"}
        if test in self.logs:
            logs.add(self.logs[test])
        logs.update(log for fixture in fixtures for log in fixture[2])
        if (native := self.native_inputs(logs)) is not None:
            opened.update(native)
            reasons = {
                reason for reason in reasons if reason[0] != "subprocess.Popen" or reason in self.collection_commands
            }
        found = {"test": test, "files": sorted(shared.union(self.relative(opened))), "escapes": bool(reasons)}
        commands = set().union(*(self.commands.get(log, set()) for log in logs))
        commands.update(*(self.collection_commands.get(reason, set()) for reason in reasons))
        if include_commands and (traces := set().union(*(self.native_traces.get(log, set()) for log in logs))):
            found["native_traces"] = sorted(traces)
        if commands and include_commands:
            found["commands"] = [
                {"event": event, "executable": executable, "arguments": arguments, "cwd": cwd}
                for event, executable, arguments, cwd in sorted(commands)
            ]
        return json.dumps({**found, "reasons": sorted(reasons)} if reasons else found)

    def shared_relative(self) -> set[str]:
        log = self.children / f"{os.getpid()}-shared"
        try:
            size = log.stat().st_size
        except FileNotFoundError:
            size = 0
        if (len(self.shared[0]), size) != self.shared_key:
            self.shared_key = (len(self.shared[0]), size)
            self.shared_files = self.kept(self.shared[0] | self.child_reads(log))
        # A shared path read before its file existed counts once the file appears, as it does at session end.
        return {relative for full, relative in self.shared_files.items() if os.path.isfile(full)}

    def finish(self, test: str) -> None:
        self.tests[test][0].update(self.child_reads(self.logs[test]))
        self.finished.parent.mkdir(parents=True, exist_ok=True)
        with self.finished.open("a") as finished:
            finished.write(self.line(test, self.shared_relative()) + "\n")

    def pytest_sessionfinish(self, session: pytest.Session | None) -> None:
        if not self.tests:
            return
        self.folder.mkdir(parents=True, exist_ok=True)
        shared = set(self.relative(self.shared[0] | self.child_reads(self.children / f"{os.getpid()}-shared")))
        for test, log in self.logs.items():
            self.tests[test][0].update(self.child_reads(log))
        lines = [self.line(test, shared) for test in self.tests]
        (self.folder / f"{uuid.uuid4().hex}.jsonl").write_text("".join(line + "\n" for line in lines))
        if report := os.environ.get("DEP_INPUTS_COMMAND_REPORT"):
            destination = Path(report)
            destination.mkdir(parents=True, exist_ok=True)
            (destination / f"{uuid.uuid4().hex}.jsonl").write_text(
                "".join(self.line(test, shared, include_commands=True) + "\n" for test in self.tests)
            )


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
    config.pluginmanager.register(plugin, "dep-inputs")


@pytest.hookimpl(hookwrapper=True, tryfirst=True)
def pytest_load_initial_conftests(early_config: pytest.Config) -> Iterator[None]:
    pytest_configure(early_config)
    plugin = early_config.pluginmanager.getplugin("dep-inputs")
    if isinstance(plugin, DepInputs):
        plugin.collecting = "initial"
    try:
        yield
    finally:
        if isinstance(plugin, DepInputs):
            plugin.collecting = None
