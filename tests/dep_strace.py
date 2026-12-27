"""Start a program under strace and read from the finished trace which files its whole process tree asked for."""

import os
import re
import shutil
import stat
import subprocess
import tempfile
import time
from collections.abc import Callable, Iterable, Mapping
from functools import cache
from typing import Any

from tests.dep_child import HOOK, running

TRACED = {"bash", "env", "gh"}
SUFFIX = ".strace"
STARTS = {"clone", "clone3", "fork", "vfork"}
UNPROVEN = {
    "chroot",
    "fsopen",
    "io_uring_setup",
    "mount",
    "move_mount",
    "open_by_handle_at",
    "open_tree",
    "pivot_root",
    "setns",
    "unshare",
}
OPENS = {"open", "openat", "openat2", "creat"}
RUNS = {"execve", "execveat"}
PAIRS = {"rename", "renameat", "renameat2", "link", "linkat"}
LINKS = {"symlink", "symlinkat"}
ABSENT = {"ENOENT", "ENOTDIR"}
SYSTEM = ("/usr/", "/bin/", "/sbin/", "/lib/", "/lib32/", "/lib64/", "/etc/")
CALLS = ",".join(["%file", "fchdir", "connect", *sorted(f"?{name}" for name in STARTS | UNPROVEN)])
OPTIONS = ("-DDD", "-f", "--seccomp-bpf", "-q", "-y", "-s", "1", "-e", "signal=none", "-e", f"trace={CALLS}")
UNFINISHED = " <unfinished ...>"
RESUMED = re.compile(r"<\.\.\. \w+ resumed>")
CALL = re.compile(r"(\w+)\((.*)\)\s+= (\?|-?\w+)(?:<((?:[^\\>]|\\.)*)>)?(?:\(deleted\))?(?: (E\w+))?(?: \(.*\))?$")
NAMED = re.compile(r'(?:(AT_FDCWD|-?\d+)(?:<((?:[^\\>]|\\.)*)>)?(?:\(deleted\))?, )?"((?:[^"\\]|\\.)*)"(\.\.\.)?')
SOCKET = re.compile(r'sun_path=(@?)"((?:[^"\\]|\\.)*)"')
ESCAPE = re.compile(rb"\\([0-7]{1,3}|x[0-9a-f]{2}|.)", re.DOTALL)
LETTERS = {b"n": b"\n", b"t": b"\t", b"r": b"\r", b"v": b"\v", b"f": b"\f"}


def plain(text: str) -> str:
    """The name strace wrote with C escapes."""

    def letter(found: re.Match[bytes]) -> bytes:
        code = found[1]
        if code[:1].isdigit():
            return bytes([int(code, 8)])
        return bytes([int(code[1:], 16)]) if len(code) == 3 else LETTERS.get(code, code)

    return os.fsdecode(ESCAPE.sub(letter, os.fsencode(text)))


def regular(path: str) -> bool:
    try:
        return stat.S_ISREG(os.stat(path).st_mode)
    except (OSError, ValueError):
        return False


class Trace:
    """What a process tree asked the system for, by the lines of its trace. Own names the recorder's folder."""

    def __init__(self, folder: str, roots: tuple[str, ...], machine: tuple[str, ...], own: str = "\0") -> None:
        self.roots, self.machine, self.own = roots, machine, own
        self.places = {root: os.path.join(os.path.realpath(root), "") for root in roots}
        self.folders = {folder}
        self.pids: set[int] = set()
        self.ended: set[int] = set()
        self.reads: set[str] = set()
        self.missing: set[str] = set()
        self.causes: set[str] = set()
        self.begun: dict[int, str] = {}

    @property
    def whole(self) -> bool:
        return bool(self.pids) and self.pids <= self.ended

    @property
    def runs(self) -> bool:
        return any(map(running, self.pids - self.ended))

    def follow(self, lines: Iterable[str]) -> None:
        for line in lines:
            number, _, text = line.partition(" ")
            if number.isdigit():
                self.pids.add(int(number))
                self.event(int(number), text.strip())
            else:
                self.causes.add("strace")

    def event(self, pid: int, text: str) -> None:
        if text.startswith("+++ "):
            self.ended.add(pid)
        elif text.endswith(UNFINISHED):
            self.begun[pid] = text.removesuffix(UNFINISHED)
        elif not text.startswith("--- "):
            if resumed := RESUMED.match(text):
                text = self.begun.pop(pid, "") + text[resumed.end() :]
            if call := CALL.match(text):
                self.call(*call.groups())
            else:
                self.causes.add("strace")

    def call(self, name: str, words: str, result: str, opened: str | None, error: str | None) -> None:
        done = error is None and result != "?"
        if name in STARTS:
            if done:
                self.pids.add(int(result))
            if "CLONE_NEW" in words:
                self.causes.add(name)
        elif name in UNPROVEN:
            if done:
                self.causes.add(name)
        elif name == "connect":
            self.connected(words, done or error == "EINPROGRESS")
        elif name == "fchdir":
            if done:
                self.entered(plain(words.partition("<")[2].rpartition(">")[0]))
        elif result != "?":
            self.asked(name, words, opened, error)

    def entered(self, folder: str) -> None:
        if folder.startswith("/"):
            self.folders.add(folder)
        else:
            self.causes.add("fchdir")

    def connected(self, words: str, done: bool) -> None:
        """A server can read for the program, so only a socket below the test's own folders is proven."""
        found = SOCKET.search(words)
        if done and found:
            places = [os.path.normpath(os.path.join(folder, plain(found[2]))) for folder in self.folders]
            if found[1] or not all(place.startswith(self.machine) for place in places):
                self.causes.add("connect")

    def asked(self, name: str, words: str, opened: str | None, error: str | None) -> None:
        names = list(NAMED.finditer(words))
        names = names[1:2] if name in LINKS else names[: 2 if name in PAIRS else 1]
        written = name == "creat" or name in OPENS and "O_WRONLY" in words.rpartition('"')[2]
        for found in names:
            if found[4]:
                self.causes.add("strace")
            for place in self.located(found[1], found[2], plain(found[3])):
                self.looked(place, name, written, error)
                if name == "chdir" and error is None:
                    self.folders.add(place)
        if name in OPENS and opened and opened.startswith("/"):
            self.looked(plain(opened), name, written, None)

    def located(self, descriptor: str | None, base: str | None, name: str) -> list[str]:
        """The places a name can mean: below the folder the trace tells, or below each folder the tree worked in."""
        if not name:
            return []
        if name.startswith("/"):
            return [name]
        if base and base.startswith("/"):
            return [os.path.join(plain(base), name)]
        if descriptor not in (None, "AT_FDCWD") and not base:
            self.causes.add("descriptor")
        return [os.path.join(folder, name) for folder in sorted(self.folders)]

    def looked(self, place: str, name: str, written: bool, error: str | None) -> None:
        for path in {os.path.normpath(place), os.path.realpath(place)}:
            path = self.named(path)
            if path.startswith(self.own) or path.endswith(HOOK):
                continue
            if f"{path}/".startswith(self.roots):
                if error in ABSENT:
                    self.missing.add(path)
                else:
                    self.inside(path, name, written)
            elif error is None and name in OPENS | RUNS and not path.startswith((*self.machine, *SYSTEM)):
                if regular(path):
                    self.causes.add("read.outside")

    def named(self, path: str) -> str:
        """A repository file by the root the recorder knows, when the path is the real place of a linked one."""
        for root, real in self.places.items():
            if not path.startswith(root) and f"{path}/".startswith(real):
                return os.path.join(root, path[len(real) :]).rstrip("/")
        return path

    def inside(self, path: str, name: str, written: bool) -> None:
        relative = next(f"{path}/"[len(root) :] for root in self.roots if f"{path}/".startswith(root))
        if relative.startswith(".git/"):
            self.causes.add("git:repository")
        elif written:
            return
        elif not os.path.isdir(path):
            self.reads.add(path)
        elif name in OPENS:
            self.reads.add(f"{path}/")

    def lines(self) -> list[str]:
        """What a log of the recorder holds for this tree: its reads, each missing file and what was not proven."""
        missing = [repr(("missing", path)) for path in sorted(self.missing)]
        return [*sorted(self.reads), *missing, *(repr(("lost", cause)) for cause in sorted(self.causes))]


def finished(path: str, trace: Callable[[], Trace], patience: float) -> Trace:
    """The trace as it stands: at once when a process of it still runs, else once it is whole or the patience, in
    seconds, to have its last lines written is over."""
    limit = time.monotonic() + patience
    while True:
        found = trace()
        if os.path.exists(path):
            with open(path, errors="surrogateescape") as lines:
                found.follow(line.rstrip("\n") for line in lines)
        if found.whole or found.runs or time.monotonic() >= limit:
            return found
        time.sleep(0.01)


@cache
def tracer() -> str | None:
    """The strace of the machine when it can follow a program here, which it cannot below another tracer."""
    program = shutil.which("strace", path="/usr/bin:/bin")
    if program is None:
        return None
    with tempfile.TemporaryDirectory() as folder:
        out = os.path.join(folder, "probe")
        command = [program, *OPTIONS, "-o", out, "/bin/sh", "-c", "exit 7"]
        done = subprocess.run(command, check=False, stdin=subprocess.DEVNULL, capture_output=True)
        if done.returncode != 7 or done.stderr:
            return None
        found = finished(out, lambda: Trace(folder, (), ("/",)), 2.0)
    return program if found.whole and not found.causes else None


def startable(name: str, folder: str, environment: Mapping[Any, Any]) -> bool:
    """Whether the system finds this program and starts it itself, and it is no Python, which reports for itself."""
    places = [name] if os.sep in name else [os.path.join(place, name) for place in os.get_exec_path(environment)]
    found = next((path for path in (os.path.join(folder, place) for place in places) if os.access(path, os.X_OK)), "")
    if not regular(found):
        return False
    try:
        with open(found, "rb") as program:
            head = program.readline(200)
    except OSError:
        return False
    return head.startswith(b"\x7fELF") or head.startswith(b"#!") and b"python" not in head


def words(options: Mapping[str, Any], environment: Mapping[Any, Any]) -> list[str]:
    """The words of a Popen the tracer can start with nothing else changed, none for any other."""
    held = ("preexec_fn", "user", "group", "extra_groups", "startupinfo")
    if any(options.get(name) is not None for name in held) or not options.get("close_fds", True):
        return []
    given, executable = options["args"], options.get("executable")
    found = [os.fsdecode(word) for word in ([given] if isinstance(given, (str, bytes, os.PathLike)) else given)]
    if options.get("shell"):
        found = [os.fsdecode(executable or "/bin/sh"), "-c", *found]
    elif executable is not None:
        return []
    if not found or os.path.basename(found[0]) not in TRACED:
        return []
    return found if startable(found[0], os.fsdecode(options.get("cwd") or ""), environment) else []


def wrapped(options: Mapping[str, Any], environment: Mapping[Any, Any], out: str) -> dict[str, Any]:
    """The arguments that change when a Popen starts its program under the tracer, which leaves the program the
    process that was started; none when it starts as it is."""
    program = tracer()
    found = words(options, environment) if program else []
    if not found:
        return {}
    return {"args": [program, *OPTIONS, "-o", out, "--", *found], "shell": False, "executable": None}


def target(command: list[str]) -> str | None:
    """The trace a command of this module writes, or None for any other command."""
    at = len(OPTIONS) + 1
    if tuple(command[1:at]) == OPTIONS and command[at : at + 1] == ["-o"] and command[at + 1].endswith(SUFFIX):
        return command[at + 1]
    return None
