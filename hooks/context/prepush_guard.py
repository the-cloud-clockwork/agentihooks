import os
import subprocess
import time
from collections.abc import Iterator
from contextlib import suppress
from pathlib import Path

from hooks.common import log
from hooks.context.git_folders import git_call, is_cut, names_folder, place, readings
from hooks.hook_manager import BlockAction

_PASS_ARGS = frozenset({"--delete", "-d", "--dry-run", "-n"})
_VALUE_OPTIONS = frozenset({"-o", "--push-option", "--exec", "--receive-pack", "--repo"})


def _push(tokens: list[str]) -> tuple[list[str], list[str]] | None:
    if not tokens or Path(tokens[0]).name != "git":
        return None
    options, call = git_call(tokens[1:])
    return (options, call[1:]) if call[:1] == ["push"] else None


def _read(command: str) -> list[tuple[list[str], list[str]]]:
    from hooks.context.shell_commands import located

    found = located(command)
    filled, *cut = readings(command)
    with suppress(ValueError):
        found = located(filled)
    for text in cut:
        with suppress(ValueError):
            found += [(tokens, folders) for tokens, folders in located(text) if is_cut(git_call(tokens[1:])[0])]
    return found


def _unspaced(spec: str) -> bool:
    return spec.startswith(":") or spec.split(":")[-1].removeprefix("refs/heads/").startswith("diffcheck/")


def _exempt(args: list[str]) -> bool:
    if _PASS_ARGS.intersection(args):
        return True
    refspecs = [arg for arg in args if not arg.startswith("-")][1:]
    return bool(refspecs) and all(_unspaced(spec) for spec in refspecs)


def _toplevel(cwd: Path) -> Path | None:
    result = subprocess.run(["git", "-C", str(cwd), "rev-parse", "--show-toplevel"], capture_output=True, text=True)
    return Path(result.stdout.strip()) if result.returncode == 0 else None


def _common_dir(cwd: Path) -> str | None:
    result = subprocess.run(
        ["git", "-C", str(cwd), "rev-parse", "--path-format=absolute", "--git-common-dir"],
        capture_output=True,
        text=True,
    )
    return result.stdout.strip() if result.returncode == 0 else None


def _path(word: str) -> str:
    return os.path.expanduser(os.path.expandvars(word))


def _own_worktree(cwd: Path, name: str) -> Path | None:
    from scripts.gates.push_stop import default_root, trees

    checkout = _toplevel(cwd)
    if checkout is None:
        return None
    found = [tree.path for tree in trees(default_root(), name) if tree.path.parent.name == checkout.name]
    return found[0] if len(found) == 1 else None


def _branch_worktree(cwd: Path, task: dict) -> Path | None:
    from scripts.gates.push_stop import default_root
    from scripts.swarm.snapshot import worktrees

    branch = task["branch"]
    candidates = [cwd]
    if task.get("worktree"):
        candidates.append(Path(task["worktree"]))
    candidates.extend(path for path in Path(default_root()).glob("*/*") if (path / ".git").is_file())
    found = {Path(target) for candidate in candidates if (target := worktrees(str(candidate), [branch])[branch])}
    return found.pop() if len(found) == 1 else None


def _swarm_cwd(cwd: Path) -> tuple[Path | None, str]:
    from scripts.gates.base import Who
    from scripts.swarm_ledger.storage import read_ledger

    who = Who.from_env()
    if not (who.pinned and who.task):
        return None, "identity binding"
    folder = Path(os.environ.get("LEDGER_DIR") or Path.home() / "development-ledger").expanduser()
    doc = read_ledger(folder, who.swarm, f"tasks/{who.task}") or {}
    task = next((row for row in doc.get("tasks", []) if row.get("id") == who.task), {})
    if not task:
        return None, "ledger task"
    if task.get("claimed_by") != who.name or task.get("state") not in ("claimed", "pr"):
        return None, "claimant or task state"
    target = _branch_worktree(cwd, task) if task.get("branch") else _own_worktree(cwd, who.name)
    return target, "worktree lookup"


def _require_directory(target: Path | None, stage: str) -> Path | None:
    from hooks.targets import is_codex

    if target is None and is_codex():
        raise BlockAction(
            f"BLOCKED: Could not resolve the push directory ({stage}). "
            "Use git -C /absolute/path/to/worktree push with the intended repository."
        )
    return target


def _push_directory(cwd: Path, selected: bool) -> Path:
    from hooks.targets.capabilities import reports_shell_cwd

    if selected:
        return cwd
    target, stage = _swarm_cwd(cwd)
    if target is not None and reports_shell_cwd() and _common_dir(target) != _common_dir(cwd):
        return cwd
    return _require_directory(target, stage) or cwd


def _folder(cwd: Path, folders: list[str]) -> Path:
    previous = cwd
    for folder in folders:
        target = previous if folder == "-" else cwd / _path(folder)
        if os.path.isdir(target):
            cwd, previous = target, cwd
    return cwd


def _checkout(folder: Path, git_dir: Path | None) -> Path | None:
    if git_dir is None:
        return _toplevel(folder)
    if not os.path.exists(git_dir):
        return None
    link = git_dir / "gitdir"
    if link.is_file():
        return Path(git_dir, link.read_text().strip()).parent
    return git_dir.parent if git_dir.name == ".git" else git_dir


def _pushes(payload: dict) -> Iterator[tuple[Path, list[str]]]:
    tool_input = payload["tool_input"]
    command = tool_input.get("command") or tool_input.get("cmd")
    if not command:
        return
    cwd = Path(payload.get("cwd") or os.getcwd(), _path(tool_input.get("workdir") or ""))
    selected = bool(tool_input.get("workdir"))
    for tokens, folders in _read(command):
        push = _push(tokens)
        if push is None or _exempt(push[1]):
            continue
        base = _push_directory(_folder(cwd, folders), selected or bool(folders) or names_folder(push[0]))
        root = _require_directory(_checkout(*place(base, push[0], "push")), "repository lookup")
        if root:
            yield root, push[1]


def _unpassed(pushes: Iterator[tuple[Path, list[str]]], seen: list[tuple[Path, list[str]]]) -> Path | None:
    from scripts.ci_prepush import passed

    for root, args in pushes:
        seen.append((root, args))
        if (root / "scripts" / "ci_prepush" / "__init__.py").is_file() and not passed(root):
            return root
    return None


def _log_unasked(pushes: list[tuple[Path, list[str]]]) -> None:
    """Log each push to dev whose changed fresh session checks nobody asked GitHub about, and hold none."""
    from scripts.ci_prepush import fresh_checks_proof, lands, passed

    for root, args in pushes:
        if passed(root) and not lands(root) and "dev" in _branches(root, args)[1]:
            fresh_checks_proof.keep(root, "", "typed push", "GitHub was not asked")


def _branches(root: Path, args: list[str]) -> tuple[str, list[str]]:
    words, rest = [], iter(args)
    for arg in rest:
        if arg in _VALUE_OPTIONS:
            next(rest, None)
        elif not arg.startswith("-"):
            words.append(arg)
    current = subprocess.run(
        ["git", "-C", str(root), "rev-parse", "--abbrev-ref", "HEAD"], capture_output=True, text=True
    ).stdout.strip()
    if not words:
        pushed = subprocess.run(
            ["git", "-C", str(root), "for-each-ref", "--format=%(push:short)", f"refs/heads/{current}"],
            capture_output=True,
            text=True,
        ).stdout.strip()
        remote, _, branch = pushed.partition("/")
        if branch:
            return remote, [branch]
    branches = []
    for spec in words[1:] or ["HEAD"]:
        if _unspaced(spec):
            continue
        branch = spec.removeprefix("+").split(":")[-1].removeprefix("refs/heads/")
        branches.append(current if branch == "HEAD" else branch)
    return (words[0] if words else "origin"), branches


def _last_push(root: Path, remote: str, branch: str) -> float | None:
    common = _common_dir(root)
    if not common:
        return None
    named = subprocess.run(["git", "-C", str(root), "remote"], capture_output=True, text=True).stdout.split()
    log_file = Path(common, "logs", "refs", "remotes", remote, branch)
    if remote not in named or not log_file.is_file():
        return None
    stamps = [
        float(line.split("\t")[0].split()[-2])
        for line in log_file.read_text().splitlines()
        if line.endswith("\tupdate by push")
    ]
    return stamps[-1] if stamps else None


def _crowded(pushes: list[tuple[Path, list[str]]], now: float) -> str | None:
    spacing = int(os.getenv("AGENTIHOOKS_PUSH_SPACING_S", "300"))
    for root, args in pushes:
        remote, branches = _branches(root, args)
        for branch in branches:
            if branch == "dev":
                continue
            last = _last_push(root, remote, branch)
            if last is not None and 0 <= now - last < spacing:
                wait = int(last + spacing - now) + 1
                after = time.strftime("%H:%M:%S", time.gmtime(last + spacing))
                return (
                    f"BLOCKED: the last push to {branch} was {int(now - last)} s ago and its Tests run is still "
                    f"running; pushing now cancels it. Keep committing locally and push {branch} after "
                    f"{after} UTC, in {wait} s, so one run grades every commit. Never leave the final commit unpushed."
                )
    return None


def check_prepush(payload: dict) -> None:
    import shlex

    try:
        pushes: list[tuple[Path, list[str]]] = []
        root = _unpassed(_pushes(payload), pushes)
        refused = None if root else _crowded(pushes, time.time())
        if not root and not refused:
            _log_unasked(pushes)
    except BlockAction:
        raise
    except Exception as exc:
        log("prepush_guard failed", {"error": str(exc)})
        return
    if refused:
        raise BlockAction(refused)
    if root is None:
        return
    command = "python -m scripts.ci_prepush"
    try:
        status = subprocess.run(
            ["git", "-C", str(root), "status", "--porcelain", "--untracked-files=no"],
            capture_output=True,
        )
        dirty = status.returncode == 0 and bool(status.stdout.strip())
    except (OSError, subprocess.SubprocessError):
        dirty = False
    if dirty:
        command = "git status --short"
    raise BlockAction(
        f"BLOCKED: HEAD in {root} has not passed `python -m scripts.ci_prepush`. "
        "Commit intended changes first, run the gate on that commit, then push. "
        f"Next: cd {shlex.quote(str(root))} && {command}"
    )
