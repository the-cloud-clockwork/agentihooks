"""Report what a child process does to the log of the test its nearest worker runs, and read such a log back.

Run at interpreter start by the site .pth that tests.dep_inputs writes, with CHILDREN naming the registration folder and
PREFIXES the repository folders and those of the interpreter and the temporary files. A line is the path of a repository
file or folder the child read, or a tuple: born and start tie each process to its parent, missing names an absent
repository file it looked for, lost names what cannot be followed.
"""

from __future__ import annotations

import os
import posix
import stat
import sys

TYPE_CHECKING = False
if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping
    from types import FrameType
    from typing import Any

    Entry = tuple[Any, ...]

HELPERS = (f"{os.sep}pathlib.py", f"{os.sep}tokenize.py")
PATHS = (*HELPERS, "genericpath.py", "posixpath.py", "<frozen genericpath>", "<frozen posixpath>")
LOADERS = ("<frozen importlib", f"{os.sep}importlib{os.sep}", "linecache.py", "<frozen runpy>", f"{os.sep}runpy.py")
DIGEST = f"{os.sep}scripts{os.sep}swarm_ledger{os.sep}server_code.py"
PKGUTIL = f"{os.sep}pkgutil.py"
RECORDERS = {"dep_child", "tests.dep_child", "tests.dep_inputs", "tests.dep_strace"}
WRAPPERS = {"opening", "metadata"}
HARNESS = ("_pytest.", "coverage.", "pytest_cov.")
ESCAPES = {"os.posix_spawn", "os.system", "os.exec", "os.spawn", "os.fork", "os.forkpty"}
LISTINGS = {"os.listdir", "os.scandir"}
RUNNING = "running"
TRACE = "GIT_TRACE2_EVENT"
INSTALLED = ("/usr/", "/bin/")
SERVER = "nats-server"
GIT_ALONE = {"init", "clone", "version", "--version"}
HOOK = f"{os.sep}dep_child.py"
DOUBTS = (OSError, RuntimeError, TypeError, ValueError)


def registered_log(children: str) -> str | None:
    import hashlib

    key = "DEP_INPUTS_LOG_" + hashlib.sha256(children.encode()).hexdigest()[:16]
    hint = os.environ.get(key)
    if hint is not None and os.path.dirname(hint) == children:
        return hint
    pid = os.getppid()
    try:
        while pid > 1:
            for suffix in ("", ".child"):
                registration = os.path.join(children, f"{pid}{suffix}")
                if identity(registration):
                    with open(registration) as found:
                        return found.read()
            with open(f"/proc/{pid}/stat", "rb") as status:
                pid = int(status.read().rpartition(b")")[2].split()[1])
    except (OSError, ValueError):
        return None
    return None


def past(frame: FrameType | None, helpers: tuple[str, ...]) -> FrameType | None:
    """The code that asked for a file, past the recorders and the helpers named."""
    while frame is not None and (
        frame.f_globals.get("__name__") in RECORDERS or frame.f_code.co_filename.endswith(helpers)
    ):
        frame = frame.f_back
    return frame


def recording(frame: FrameType | None) -> bool:
    """Whether a recorder itself looks at a file, not a program that calls through a recorder's wrapper."""
    return frame is not None and frame.f_globals.get("__name__") in RECORDERS and frame.f_code.co_name not in WRAPPERS


def loading(frame: FrameType | None) -> bool:
    """Whether the code that opened a file, past pathlib and tokenize helpers, is an import or traceback lookup."""
    frame = past(frame, HELPERS)
    return frame is not None and any(loader in frame.f_code.co_filename for loader in LOADERS)


def digesting(frame: FrameType | None) -> bool:
    """Whether the code that opened a file, past pathlib and tokenize helpers, is the ledger server code digest."""
    frame = past(frame, HELPERS)
    return frame is not None and frame.f_code.co_filename.endswith(DIGEST)


def extending(frame: FrameType | None) -> bool:
    """Whether the import system looks for a package's further folders."""
    return frame is not None and frame.f_code.co_name == "extend_path" and frame.f_code.co_filename.endswith(PKGUTIL)


def identity(path: str) -> tuple[int, int] | None:
    """The device and inode of a path, asked of the system directly so that no recorder counts the look."""
    try:
        found = posix.stat(path)
    except (OSError, ValueError):
        return None
    return found.st_dev, found.st_ino


def placed(path: str | bytes | os.PathLike[Any], folder: int | None) -> str:
    """A path by its name, one asked for below an open folder by the name of that folder."""
    name = os.fsdecode(path)
    return name if folder is None else os.path.join(os.readlink(f"/proc/self/fd/{folder}"), name)


def includes(path: str, roots: tuple[str, ...]) -> bool:
    """Whether a git configuration file takes in another file or names the repository."""
    try:
        with open(path, "rb") as config:
            text = config.read().lower()
    except OSError:
        return False
    return b"[include" in text or any(os.fsencode(root.rstrip(os.sep)).lower() in text for root in roots)


def apart(command: list[str], base: str, environment: Mapping[Any, Any], roots: tuple[str, ...]) -> bool:
    """Whether a git call starts outside the repository and names nothing in it, by its words, its variables or its
    configuration files, each followed to its real place."""
    roots = (*roots, *(os.path.join(os.path.realpath(root), "") for root in roots))
    values = {os.fsdecode(name): os.fsdecode(value) for name, value in environment.items()}
    rest = command[1:]
    while rest and rest[0].startswith("-") and rest[0] not in GIT_ALONE:
        if rest[0] == "-C":
            base = os.path.join(base, *rest[1:2])
        rest = rest[2 if rest[0] in {"-C", "-c"} else 1 :]

    def inside(path: str) -> bool:
        return os.path.join(os.path.realpath(path), "").startswith(roots)

    if inside(base) and rest[:1] not in ([word] for word in GIT_ALONE):
        return False
    for text in (*command[1:], *(value for name, value in values.items() if name[:4] == "GIT_" and name != TRACE)):
        places = [os.path.join(base, piece) for piece in (text, *text.replace("=", ":").split(":"))]
        if any(root.rstrip(os.sep) in text for root in roots) or any(identity(p) and inside(p) for p in places):
            return False
    home = values.get("HOME", "")
    configs = [
        os.path.join(home, ".gitconfig"),
        os.path.join(values.get("XDG_CONFIG_HOME") or os.path.join(home, ".config"), "git", "config"),
        *(values[name] for name in ("GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM") if name in values),
    ]
    return not any(includes(path, roots) for path in configs)


def alone(program: str, words: list[str], base: str, roots: tuple[str, ...]) -> bool:
    """Whether a message server starts on nothing of the repository: it is a program from elsewhere, no script of its
    name, and neither its words nor the files these name include a file, take in a variable or name the repository."""
    import re

    roots = (*roots, *(os.path.join(os.path.realpath(root), "") for root in roots))
    if program.startswith(roots) or os.path.realpath(program).startswith(roots):
        return False
    texts = list(words)
    with open(program, "rb") as binary:
        if binary.read(4) != b"\x7fELF":
            return False
    for word in words:
        if identity(place := os.path.join(base, word)) and os.path.isfile(place):
            with open(place) as config:
                texts.append(config.read())
            if re.search(r"include|(?<![\"'\w])\$\w", texts[-1]):
                return False
    names = {name for text in texts for name in (text, *re.split(r"[\s\"'=:,;(){}\[\]]+", text)) if name}
    places = [os.path.join(base, name) for name in names if "\n" not in name]
    return not any(root.rstrip(os.sep) in text for root in roots for text in texts) and not any(
        identity(place) and os.path.join(os.path.realpath(place), "").startswith(roots) for place in places
    )


def started(args: tuple[Any, ...], frame: FrameType | None, roots: tuple[str, ...]) -> Entry:
    """The entry of a process a Popen starts: its parent, the program file the system will find and the arguments, or
    for a git call that stays apart from the repository its arguments, to be found in git's own trace."""
    program, command, folder, environment = args
    if frame is None or frame.f_locals.get("preexec_fn") is not None:
        return "lost", "preexec_fn"
    name = os.fsdecode(program)
    base = os.path.join(os.getcwd(), os.fsdecode(folder or ""))
    names = [name] if os.sep in name else [os.path.join(place, name) for place in os.get_exec_path(environment)]
    places = [os.path.join(base, place) for place in names]
    found = next((place for place in places if posix.access(place, os.X_OK)), None)
    words = [os.fsdecode(part) for part in command]
    if found and os.path.basename(name) == "git" and found.startswith(INSTALLED):
        if apart(words, base, os.environ if environment is None else environment, roots):
            return "git", ["git", *words[1:]]
    if found and os.path.basename(name) == SERVER and alone(found, words[1:], base, roots):
        return "alone", SERVER
    return "start", os.getpid(), identity(found) if found else None, words


def became(start: Entry, born: Entry) -> bool:
    """Whether a process that reported is the one a start names: the same program file with the same arguments, or the
    interpreter of the script the start ran."""
    program, command = start[2:]
    interpreter, ran, scripts = born[3:]
    if program is None:
        return False
    if ran == command:
        return bool(program == interpreter)
    at = len(ran) - len(command)
    return 0 < at <= len(scripts) and scripts[at - 1] == program and ran[at + 1 :] == command[1:]


def running(pid: int) -> bool:
    try:
        with open(f"/proc/{pid}/stat", "rb") as status:
            return status.read().rpartition(b")")[2].split()[0] not in (b"Z", b"X")
    except (OSError, IndexError):
        return False


def watched() -> bool:
    """Whether a tracer follows this process, which takes each look at a file for one of the program."""
    try:
        with open("/proc/self/status", "rb") as status:
            return any(line.split() != [b"TracerPid:", b"0"] for line in status if line.startswith(b"TracerPid:"))
    except OSError:
        return False


def entries(lines: Iterable[str]) -> list[Entry]:
    """The tuples among a log's lines; one that cannot be read counts as lost."""
    import ast

    found: list[Entry] = []
    for line in lines:
        if line.startswith("("):
            try:
                found.append(ast.literal_eval(line))
            except (SyntaxError, ValueError):
                found.append(("lost", "report"))
    return found


def unfollowed(found: list[Entry]) -> str:
    """What keeps the processes of these entries from being followed whole, or an empty text. A trace that is whole
    speaks for each process it names, whatever that process reported of its own."""
    lost = next((entry[1] for entry in found if entry[0] == "lost"), None)
    if lost is not None:
        return str(lost)
    traced = {pid for entry in found if entry[0] == "within" for pid in entry[1]}
    born: dict[int, list[Entry]] = {}
    for entry in found:
        if entry[0] == "born" and entry[1] not in traced:
            born.setdefault(entry[2], []).append(entry)
    pids = [entry[1] for children in born.values() for entry in children]
    if any(entry[0] == "trace" for entry in found):
        return RUNNING
    for start in found:
        if start[0] == "start" and start[1] not in traced:
            children = born.get(start[1], [])
            child = next((child for child in children if became(start, child)), None)
            if child is None:
                return os.path.basename(start[3][0]) or "unnamed"
            children.remove(child)
    if any(born.values()):
        return "unstarted"
    return RUNNING if any(map(running, pids)) else ""


class Reporter:
    def __init__(self, log: str, own: str, roots: tuple[str, ...], machine: tuple[str, ...]) -> None:
        self.log, self.own, self.roots, self.machine = log, own, roots, machine
        self.seen: set[str] = set()
        self.descriptor = self.open_log()
        self.held = os.fstat(self.descriptor)

    def open_log(self) -> int:
        return os.open(self.log, os.O_WRONLY | os.O_APPEND | os.O_CREAT)

    def write(self, line: str) -> None:
        """Append a line, through a new descriptor when the program closed or reused the held one."""
        try:
            whole = os.path.samestat(os.fstat(self.descriptor), self.held)
        except OSError:
            whole = False
        if not whole:
            self.descriptor = self.open_log()
        os.write(self.descriptor, os.fsencode(line + "\n"))

    def once(self, line: str) -> None:
        if line not in self.seen:
            self.write(line)
            self.seen.add(line)

    def lost(self, cause: str) -> None:
        self.once(repr(("lost", cause)))

    def audit(self, event: str, args: tuple[Any, ...]) -> None:
        """Report the event. Nothing raises here, since that would fail the call the hook observes."""
        try:
            if event == "open":
                self.opened(args, sys._getframe().f_back)
            elif event == "exec":
                path = os.path.normpath(args[0].co_filename)
                if path.startswith(self.roots):
                    self.once(path)
            elif event == "subprocess.Popen":
                self.write(repr(started(args, sys._getframe().f_back, self.roots)))
            elif event in LISTINGS:
                self.listed(args[0], sys._getframe().f_back)
            elif event in ESCAPES:
                self.lost(event)
        except DOUBTS:
            self.doubt(event)

    def doubt(self, cause: str) -> None:
        try:
            self.lost(cause)
        except OSError:
            pass

    def opening(self, operation: Callable[..., int], path: Any, *args: Any, dir_fd: int | None = None) -> int:
        """Open a file as os.open does; its frame tells the audit hook the folder the path starts from."""
        return operation(path, *args, dir_fd=dir_fd)

    def opened(self, args: tuple[Any, ...], frame: FrameType | None) -> None:
        path, mode, flags = args
        folder = None
        if frame is not None and frame.f_globals.get("__name__") == "dep_child":
            if frame.f_code.co_name != "opening":
                return
            folder = frame.f_locals["dir_fd"]
        writes = flags & 3 == os.O_WRONLY if mode is None else set(str(mode)) & set("wax")
        if isinstance(path, (str, bytes, os.PathLike)) and not writes:
            self.look(placed(path, folder), None, frame)

    def look(self, path: str, present: bool | None, frame: FrameType | None) -> None:
        """Report a file the program opens, or one it asks about when its presence is known."""
        full = os.path.abspath(path)
        named = os.path.basename(full).startswith("<") and full.endswith(">")
        if named or full.startswith(self.own) or full.endswith((".pyc", HOOK)) or digesting(frame):
            return
        if full.endswith(".py") and loading(frame):
            return
        if full.startswith(self.roots):
            if identity(full) if present is None else present:
                self.once(full)
            elif not extending(frame):
                self.once(repr(("missing", full)))
        elif present is None and not full.startswith(self.machine) and self.regular(full):
            self.lost("read.outside")

    def regular(self, path: str) -> bool:
        try:
            return stat.S_ISREG(posix.stat(path).st_mode)
        except (OSError, ValueError):
            return False

    def listed(self, path: Any, frame: FrameType | None) -> None:
        if loading(frame) or digesting(frame):
            return
        name = placed("", path) if isinstance(path, int) else os.fsdecode(path or ".")
        folder = os.path.join(os.path.abspath(name), "")
        if folder.startswith(self.roots) and not folder.startswith(self.own):
            self.once(folder)

    def metadata(self, operation: Callable[..., Any], path: Any, *args: Any, **options: Any) -> Any:
        found = None
        try:
            found = operation(path, *args, **options)
            return found
        finally:
            if isinstance(path, (str, bytes, os.PathLike)):
                try:
                    self.asked(placed(path, options.get("dir_fd")), found, past(sys._getframe(1), PATHS))
                except DOUBTS:
                    self.doubt("metadata")

    def asked(self, path: str, found: Any, frame: FrameType | None) -> None:
        """Report a look at a file's state, but for present sources and folders, which other reports cover."""
        present = found is not None and found is not False
        if frame is not None and str(frame.f_globals.get("__name__")).startswith(HARNESS):
            return
        if not present or not (
            path.endswith((".py", ".pyc")) or isinstance(found, os.stat_result) and stat.S_ISDIR(found.st_mode)
        ):
            self.look(path, present, frame)

    def observe_calls(self) -> None:
        """Wrap the calls no audit event describes whole, and keep them in the sets that tell what they support."""
        from functools import partial

        for name in ("open", "stat", "lstat", "access"):
            original = getattr(os, name)
            wrapper: Callable[..., Any] = self.opening if name == "open" else self.metadata
            reported = partial(wrapper, original)
            setattr(os, name, reported)
            for supported in (
                os.supports_dir_fd,
                os.supports_effective_ids,
                os.supports_fd,
                os.supports_follow_symlinks,
            ):
                if original in supported:
                    supported.add(reported)


def follow(children: str, roots: tuple[str, ...], machine: tuple[str, ...]) -> None:
    import atexit
    from pathlib import Path

    followed: set[str] = sys.__dict__.setdefault("_dep_child_followed", set())
    if children in followed or (log := registered_log(children)) is None:
        return
    followed.add(children)
    registration = Path(children) / f"{os.getpid()}.child"
    registration.write_text(log)
    atexit.register(registration.unlink, missing_ok=True)
    reporter = Reporter(log, os.path.join(os.path.dirname(children), ""), roots, machine)
    sys.addaudithook(reporter.audit)
    reporter.observe_calls()
    interpreter = identity(os.readlink("/proc/self/exe"))
    scripts = [] if watched() else [identity(part) for part in sys.orig_argv[1:4]]
    reporter.write(repr(("born", os.getpid(), os.getppid(), interpreter, sys.orig_argv, scripts)))


if __name__ == "dep_child":
    follow(CHILDREN, *PREFIXES)  # noqa: F821
