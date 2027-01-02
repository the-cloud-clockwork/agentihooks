import os
import subprocess
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

from hooks.common import log
from hooks.context.git_folders import after_cds, git_call, located_readings, names_folder, place
from hooks.hook_manager import BlockAction

_PASS_ARGS = frozenset({"--delete", "-d", "--dry-run", "-n"})
_VALUE_OPTIONS = frozenset({"-o", "--push-option", "--exec", "--receive-pack", "--repo"})


def _push(tokens: list[str]) -> tuple[list[str], list[str]] | None:
    if not tokens or Path(tokens[0]).name != "git":
        return None
    options, call = git_call(tokens[1:])
    return (options, call[1:]) if call[:1] == ["push"] else None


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


def _checkout(folder: Path, git_dir: Path | None) -> Path | None:
    if git_dir is None:
        return _toplevel(folder)
    if not os.path.exists(git_dir):
        return None
    link = git_dir / "gitdir"
    if link.is_file():
        return Path(git_dir, link.read_text().strip()).parent
    return git_dir.parent if git_dir.name == ".git" else git_dir


def _command(payload: dict[str, Any]) -> str:
    tool_input = payload["tool_input"]
    return tool_input.get("command") or tool_input.get("cmd") or ""


def _pushes(payload: dict) -> Iterator[tuple[Path, list[str]]]:
    tool_input = payload["tool_input"]
    command = _command(payload)
    if not command:
        return
    cwd = Path(payload.get("cwd") or os.getcwd(), _path(tool_input.get("workdir") or ""))
    selected = bool(tool_input.get("workdir"))
    for tokens, folders in located_readings(command):
        push = _push(tokens)
        if push is None or _exempt(push[1]):
            continue
        base = _push_directory(after_cds(cwd, folders), selected or bool(folders) or names_folder(push[0]))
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


def _check_landings(pushes: list[tuple[Path, list[str]]], payload: dict[str, Any]) -> str | None:
    from scripts.ci_prepush import fresh_checks_proof, lands, passed
    from scripts.gates.base import Call
    from scripts.gates.build_landing import BuildLandingGate
    from scripts.gates.entry import refused

    for root, args in pushes:
        if not passed(root):
            continue
        revisions = [source for source, branch in _refspecs(root, args)[1] if branch == "dev"]
        if not revisions:
            continue
        call = Call.from_payload({**payload, "tool_name": "Bash", "cwd": str(root)})
        for revision in dict.fromkeys(revisions):
            if reason := refused(BuildLandingGate(revision=revision), call, os.environ):
                return reason
        if not lands(root):
            fresh_checks_proof.keep(root, "", "typed push", "GitHub was not asked")
    return None


def _refspecs(root: Path, args: list[str]) -> tuple[str, list[tuple[str, str]]]:
    words: list[str] = []
    rest = iter(args)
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
            return remote, [("HEAD", branch)]
    refs = []
    for spec in words[1:] or ["HEAD"]:
        if _unspaced(spec):
            continue
        source, separator, target = spec.removeprefix("+").partition(":")
        branch = (target if separator else source).removeprefix("refs/heads/")
        refs.append((source, current if branch == "HEAD" else branch))
    return (words[0] if words else "origin"), refs


def _settled(payload: dict[str, Any]) -> bool:
    words = [tokens for tokens, _ in located_readings(_command(payload)) if tokens]
    last = max((end for end, tokens in enumerate(words, 1) if _push(tokens)), default=0)
    return all(_push(tokens) or tokens[0] == "cd" for tokens in words[:last])


def _forced(args: list[str]) -> bool:
    short = "".join(arg for arg in args if arg.startswith("-") and not arg.startswith("--"))
    return "f" in short or any(arg in ("--force", "--mirror") or arg.startswith("+") for arg in args)


def _held(root: Path, remote: str, source: str, branch: str) -> bool:
    commits = [f"{source}^{{commit}}", f"refs/remotes/{remote}/{branch}^{{commit}}"]
    read = subprocess.run(["git", "-C", str(root), "rev-parse", *commits], capture_output=True, text=True)
    return read.returncode == 0 and len(set(read.stdout.split())) == 1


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


def push_spacing() -> int:
    return int(os.getenv("AGENTIHOOKS_PUSH_SPACING_S", "300"))


def _crowded(pushes: list[tuple[Path, list[str]]], now: float, settled: bool = False) -> str | None:
    spacing = push_spacing()
    for root, args in pushes:
        remote, refs = _refspecs(root, args)
        for source, branch in refs:
            if branch == "dev":
                continue
            last = _last_push(root, remote, branch)
            if last is not None and 0 <= now - last < spacing:
                if settled and not _forced(args) and _held(root, remote, source, branch):
                    continue
                wait = int(last + spacing - now) + 1
                after = time.strftime("%H:%M:%S", time.gmtime(last + spacing))
                return (
                    f"BLOCKED: the last push to {branch} was {int(now - last)} s ago and its Tests run is still "
                    f"running; pushing now cancels it. Keep committing locally and push {branch} after "
                    f"{after} UTC, in {wait} s, so one run grades every commit. Never leave the final commit unpushed."
                )
    return None


def check_prepush(payload: dict[str, Any]) -> None:
    import shlex

    try:
        pushes: list[tuple[Path, list[str]]] = []
        root = _unpassed(_pushes(payload), pushes)
        refused = None if root else _crowded(pushes, time.time(), _settled(payload))
        if not root and not refused:
            refused = _check_landings(pushes, payload)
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
