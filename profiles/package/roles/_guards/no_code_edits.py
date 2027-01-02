import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

PLANNERS = {"master", "planner"}
BUILTIN_WRITES = {"edit", "write", "notebookedit"}
SERENA_WRITES = {
    f"mcp__serena__{name}"
    for name in (
        "replace_symbol_body",
        "insert_after_symbol",
        "insert_before_symbol",
        "rename_symbol",
        "replace_content",
        "replace_in_files",
        "safe_delete_symbol",
    )
}


def _allowed_roots(role: str, home: Path) -> list[Path]:
    from hooks.context import master_coding

    roots = [(home / "scratchpad").resolve()]
    if role in PLANNERS:
        config = Path(os.environ.get("CLAUDE_CONFIG_DIR") or home / ".claude")
        roots.append((config / "plans").resolve())
    swarm = os.environ.get("AGENTIHOOKS_SWARM", "")
    task = os.environ.get("AGENTIHOOKS_SWARM_TASK", "")
    if not master_coding.MASTER_TASK.fullmatch(task) and all(
        re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", value) for value in (swarm, task)
    ):
        folder = home.resolve() / ".agentihooks" / "swarm" / swarm / "tasks" / task
        if folder.resolve() == folder:
            roots.append(folder)
    return roots


def _inside(tool: str, value: str, cwd: Path, roots: list[Path]) -> bool:
    path = Path(value).expanduser()
    if tool == "mcp__serena__rename_symbol" or (tool in SERENA_WRITES and not path.is_absolute()):
        return False
    target = (path if path.is_absolute() else cwd / path).resolve()
    return any(target.is_relative_to(root) for root in roots)


def hotfix_open(payload: dict, role: str) -> bool:
    """The operator typed allow-master-coding in this master session and has not closed it."""
    if role != "master":
        return False
    from hooks.context import master_coding

    return master_coding.is_open(str(payload.get("session_id") or ""))


def _delegated(payload: dict, role: str) -> bool:
    from hooks.context import master_coding

    return (
        role == "master"
        and bool(payload.get("agent_id"))
        and master_coding.is_master(str(payload.get("session_id") or ""))
    )


def allowed_roots(payload: dict[str, Any], role: str, home: Path) -> list[Path]:
    roots = _allowed_roots(role, home)
    if _delegated(payload, role) or hotfix_open(payload, role):
        roots.append((home / "dev" / "worktrees").resolve())
    return roots


def _tracked(path: Path) -> bool:
    directory, name = (path, ".") if path.is_dir() else (path.parent, path.name)
    result = subprocess.run(
        ["git", "--literal-pathspecs", "-C", str(directory), "ls-files", "--error-unmatch", "--", name],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        timeout=2,
        check=False,
    )
    if result.returncode not in {0, 1, 128}:
        raise OSError("git could not read tracked paths")
    return result.returncode == 0


def _master_file_deny(payload: dict[str, Any], home: Path, value: str, target: Path | None) -> str:
    from hooks.context import refusal_trace

    try:
        if target is None:
            refusal_trace.allowed(payload, "master shell target is known only at runtime")
            return ""
        if any(target.is_relative_to(root) for root in allowed_roots(payload, "master", home)):
            return ""
        if not hotfix_open(payload, "master") and _tracked(target):
            return (
                f"master cannot write through the shell: the command writes {value}, a tracked repository path. "
                "Send the change to an engineer; the operator can open the emergency window with allow-master-coding."
            )
    except Exception as error:
        refusal_trace.allowed(payload, f"master shell decision failed open: {type(error).__name__}")
    return ""


def _master_shell_deny(payload: dict[str, Any], home: Path) -> str:
    from hooks.context import refusal_trace
    from hooks.context.read_only_shell import file_writes

    try:
        cwd = Path(payload.get("cwd") or os.getcwd())
        command = str(payload["tool_input"].get("command") or "")
        for value, target in file_writes(command, cwd):
            reason = _master_file_deny(payload, home, value, target)
            if reason:
                return reason
    except Exception as error:
        refusal_trace.allowed(payload, f"master shell decision failed open: {type(error).__name__}")
    return ""


def _shell_deny(payload: dict[str, Any], role: str, home: Path) -> str:
    from hooks.context.read_only_shell import write_reason

    if role == "master":
        return _master_shell_deny(payload, home)
    cwd = Path(payload.get("cwd") or os.getcwd())
    found = write_reason(str(payload["tool_input"].get("command") or ""), cwd, _allowed_roots(role, home))
    if not found:
        return ""
    return (
        f"{role} cannot write through the shell: the command {found}. "
        "Reads, ~/scratchpad and the task folder stay open; send the change to its author."
    )


def deny_reason(payload: dict[str, Any], role: str, home: Path) -> str:
    tool = payload["tool_name"].lower()
    if tool == "bash":
        return _shell_deny(payload, role, home)
    if tool not in BUILTIN_WRITES | SERENA_WRITES:
        return ""
    inputs = payload["tool_input"]
    paths = [inputs[key] for key in ("file_path", "notebook_path", "relative_path") if key in inputs]
    paths.extend(inputs.get("file_paths", []))
    cwd = Path(payload.get("cwd") or os.getcwd())
    roots = allowed_roots(payload, role, home)
    if _delegated(payload, role) or hotfix_open(payload, role):
        from hooks.context.master_coding import closed_in_window

        if any(closed_in_window(value, cwd) for value in paths):
            return "master hotfix window: credential files stay closed."
        relative = all(value and not Path(value).expanduser().is_absolute() for value in paths)
        if tool in SERENA_WRITES - {"mcp__serena__rename_symbol"} and paths and relative:
            return ""
    if paths and all(_inside(tool, value, cwd, roots) for value in paths):
        return ""
    return f"{role} cannot edit outside ~/scratchpad; send the change to its author."


def main(role: str) -> int:
    try:
        reason = deny_reason(json.load(sys.stdin), role, Path.home())
    except Exception:
        reason = f"{role} cannot evaluate the coding window; edits stay closed."
    if reason:
        print(reason, file=sys.stderr)
        return 2
    return 0
