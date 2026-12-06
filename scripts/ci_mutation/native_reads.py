import ast
import re
from pathlib import Path


def file_reads(line: str, cwd: Path, roots: tuple[str, ...], output: Path) -> set[str] | None:
    call = re.search(
        r"\b(open|openat|openat2|newfstatat|stat|statx|lstat|access|faccessat|faccessat2|readlink|readlinkat|mkdir|mkdirat|unlink|unlinkat|rename|renameat|renameat2|rmdir|chmod|fchmodat|utimensat|link|linkat|symlink|symlinkat)\(",
        line,
    )
    if call is None:
        return set()
    quoted = re.search(r'"(?:[^"\\]|\\.)*"', line[call.end() :])
    if quoted is None:
        return None
    raw = ast.literal_eval(quoted.group())
    directory = re.search(r"(?:AT_FDCWD|\d+)<([^>]+)>", line[call.end() :])
    path = Path(raw)
    if not path.is_absolute():
        path = (Path(directory.group(1)) if directory else cwd) / path
    full = str(path.resolve())
    if not full.startswith(roots) or path.is_relative_to(output):
        return set()
    if call.group(1) in {
        "mkdir",
        "mkdirat",
        "unlink",
        "unlinkat",
        "rename",
        "renameat",
        "renameat2",
        "rmdir",
        "chmod",
        "fchmodat",
        "utimensat",
        "link",
        "linkat",
        "symlink",
        "symlinkat",
    }:
        return None
    if ".git" in path.parts or " = -1 " in line or not path.exists():
        return None
    if call.group(1).startswith("open") and any(flag in line for flag in ("O_WRONLY", "O_RDWR", "O_CREAT", "O_TRUNC")):
        return None
    return {full} if path.is_file() else set()


def known_line(line: str) -> bool:
    syscall = re.match(r"^\d+\s+([a-z0-9_]+)\(", line)
    return (
        syscall is not None
        and syscall.group(1)
        in {
            "execve",
            "execveat",
            "open",
            "openat",
            "openat2",
            "newfstatat",
            "stat",
            "statx",
            "lstat",
            "access",
            "faccessat",
            "faccessat2",
            "readlink",
            "readlinkat",
            "chdir",
            "getcwd",
            "getdents64",
            "exit",
            "exit_group",
            "mkdir",
            "mkdirat",
            "unlink",
            "unlinkat",
            "rename",
            "renameat",
            "renameat2",
            "rmdir",
            "chmod",
            "fchmodat",
            "utimensat",
            "link",
            "linkat",
            "symlink",
            "symlinkat",
        }
        and not any(word in line for word in ("<unfinished", "resumed>"))
    )


def native_reads(trace: Path, cwd: Path, roots: tuple[str, ...], output: Path) -> set[str] | None:
    if not trace.is_file():
        return None
    lines = trace.read_text().splitlines()
    if not lines or not any("exit_group(" in line for line in lines):
        return None
    found = set[str]()
    executions = 0
    for line in lines:
        if "execve(" in line or "execveat(" in line:
            executions += 1
            if executions > 1:
                return None
            continue
        if not known_line(line):
            return None
        if "chdir(" in line:
            changed = re.search(r'chdir\(("(?:[^"\\\\]|\\\\.)*")\) = 0', line)
            if changed is None:
                return None
            directory = Path(ast.literal_eval(changed.group(1)))
            cwd = directory if directory.is_absolute() else cwd / directory
            continue
        if "getdents64(" in line:
            directory = re.search(r"getdents64\(\d+<([^>]+)>", line)
            if directory is None or str(Path(directory.group(1)).resolve()).startswith(roots):
                return None
            continue
        reads = file_reads(line, cwd, roots, output)
        if reads is None:
            return None
        found.update(reads)
    return found
