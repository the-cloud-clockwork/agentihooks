from __future__ import annotations

import argparse
import ast
import json
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

from hooks.context._strip import shell_texts
from hooks.context.shell_commands import background_count, commands
from hooks.lifecycle.owned_records import POLICIES

INVENTORY = "scripts/process_launches.json"
ASYNC = {
    "subprocess.Popen",
    "asyncio.create_subprocess_exec",
    "asyncio.create_subprocess_shell",
    "os.fork",
    "os.forkpty",
    "os.posix_spawn",
    "os.posix_spawnp",
    "os.system",
    "multiprocessing.Process",
    "multiprocessing.Pool",
    "concurrent.futures.ProcessPoolExecutor",
}
SYNC = {"subprocess.run", "subprocess.call", "subprocess.check_call", "subprocess.check_output"}
SDK = "scripts.mcp_client.connect"
WORDS = {name.rpartition(".")[2] for name in ASYNC} | {name.partition(".")[0] for name in SYNC} | {SDK.split(".")[1]}
NAMED = re.compile(rf"\b(?:{'|'.join(sorted(WORDS))}|(?i:popen))\b")
RECORDERS = ("scripts.owned_exec.", "scripts.owned_launches.", "hooks.lifecycle.owned_records.")
MEASURED = "the mutation run ends the whole process group before it returns, inside a CI job that ends with its pod"
SERVED = "the ledger server sweep of hooks.lifecycle.ledger_servers ends it by its own record"
SMOKED = "the smoke runs without the package and ends every session it opened when it ends"
COVERED = {
    "scripts/claude_slot_smoke.py:World.run:subprocess.Popen:1": SMOKED,
    "scripts/ci_mutation/runner.py:measure_process:subprocess.Popen:1": MEASURED,
    "scripts/swarm_ledger/ledger_hook.py:serve_ledgers:subprocess.Popen:1": SERVED,
    "scripts/swarm_ledger/ledger_server.py:start_server:subprocess.Popen:1": SERVED,
    "scripts/swarm_ledger/server_handoff.py:spawn:subprocess.Popen:1": SERVED,
}
DELEGATED = {
    ("scripts/codex_session/attach.py", "attach", "run"),
    ("scripts/herdr_host.py", "open_pane", "_cli"),
    ("scripts/herdr_host.py", "open_command", "_cli"),
}
DELEGATING = {path for path, _, _ in DELEGATED}


@dataclass(frozen=True)
class Launch:
    key: str
    bounded: bool
    unrecorded: bool = False


class Starts(ast.NodeVisitor):
    def __init__(self, path: str, may_detach: bool) -> None:
        self.path = path
        self.may_detach = may_detach
        self.aliases: dict[str, str] = {}
        self.stack: list[str] = []
        self.counts: Counter[str] = Counter()
        self.sites: list[Launch] = []
        self.recording = False

    def visit_Name(self, node: ast.Name) -> None:
        pass

    def visit_Constant(self, node: ast.Constant) -> None:
        pass

    def qualified(self, node: ast.AST) -> str:
        if isinstance(node, ast.Name):
            return self.aliases.get(node.id, node.id)
        if isinstance(node, ast.Attribute):
            return f"{self.qualified(node.value)}.{node.attr}"
        if isinstance(node, ast.Call):
            return f"{self.qualified(node.func)}()"
        return ""

    def visit_Module(self, node: ast.Module) -> None:
        for item in ast.walk(node):
            if isinstance(item, ast.Import):
                self.visit_Import(item)
            elif isinstance(item, ast.ImportFrom):
                self.visit_ImportFrom(item)
        self.generic_visit(node)

    def visit_Import(self, node: ast.Import) -> None:
        for alias in node.names:
            first = alias.name.split(".")[0]
            self.aliases[alias.asname or first] = alias.name if alias.asname else first

    def visit_ImportFrom(self, node: ast.ImportFrom) -> None:
        for alias in node.names:
            self.aliases[alias.asname or alias.name] = f"{node.module}.{alias.name}"

    def scope(self, node: ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef) -> None:
        aliases = self.aliases.copy()
        self.stack.append(node.name)
        if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            arguments = [*node.args.posonlyargs, *node.args.args]
            for argument, default in zip(arguments[-len(node.args.defaults) :], node.args.defaults):
                operation = self.qualified(default)
                if operation in ASYNC | SYNC:
                    self.aliases[argument.arg] = operation
        recording, self.recording = self.recording, self.recording or (self.may_detach and self.records(node))
        self.generic_visit(node)
        self.recording = recording
        self.stack.pop()
        self.aliases = aliases

    def visit_FunctionDef(self, node: ast.FunctionDef) -> None:
        self.scope(node)

    def visit_AsyncFunctionDef(self, node: ast.AsyncFunctionDef) -> None:
        self.scope(node)

    def visit_ClassDef(self, node: ast.ClassDef) -> None:
        self.scope(node)

    def visit_Assign(self, node: ast.Assign) -> None:
        operation = self.qualified(node.value)
        if operation in ASYNC | SYNC:
            for target in node.targets:
                if isinstance(target, ast.Name):
                    self.aliases[target.id] = operation
        self.generic_visit(node)

    def visit_Call(self, node: ast.Call) -> None:
        operation = self.qualified(node.func)
        function = ".".join(self.stack) or "<module>"
        injected = operation.rsplit(".", 1)[-1].lower() == "popen"
        delegated = (self.path, function, operation) in DELEGATED
        sdk = operation == SDK
        if operation in ASYNC | SYNC or injected or delegated or sdk:
            prefix = f"{self.path}:{function}:{operation}"
            self.counts[prefix] += 1
            detached = any(
                word.arg == "start_new_session" and isinstance(word.value, ast.Constant) and word.value.value is True
                for word in node.keywords
            )
            self.sites.append(
                Launch(f"{prefix}:{self.counts[prefix]}", operation in SYNC, detached and not self.recording)
            )
        self.generic_visit(node)

    def records(self, node: ast.AST) -> bool:
        calls = (self.qualified(item.func) for item in ast.walk(node) if isinstance(item, ast.Call))
        return any(call.startswith(RECORDERS) for call in calls)


def shell_starts(path: Path, name: str) -> list[Launch]:
    counts: Counter[str] = Counter()
    sites: list[Launch] = []
    original = path.read_text(encoding="utf-8")
    for words in commands(original):
        if not words:
            continue
        operation = shell_operation(words[0], words[1:3])
        if operation:
            counts[operation] += 1
            stays = operation == "container" and not any("--rm" == word or "owned[@]" in word for word in words)
            sites.append(Launch(f"{name}:<shell>:{operation}:{counts[operation]}", False, stays))
    for text in [original, *shell_texts(original)]:
        for _ in range(background_count(text)):
            counts["background"] += 1
            sites.append(Launch(f"{name}:<shell>:background:{counts['background']}", False))
    return sites


def shell_operation(token: str, following: list[str]) -> str:
    if token in {"docker", "podman"} and following and following[0] in {"run", "create"}:
        return "container"
    if token == "tmux" and following and following[0] in {"new-session", "new"}:
        return "session"
    if token == "herdr" and following and following[0] in {"server", "session"}:
        return "session"
    if token.strip("\n") == "&" or token == "nohup":
        return "background"
    return ""


def python_starts(root: Path, name: str) -> list[Launch]:
    path = root / name
    text = path.read_text(encoding="utf-8")
    if name not in DELEGATING and not NAMED.search(text):
        return []
    visitor = Starts(name, "start_new_session" in text)
    visitor.visit(ast.parse(text, filename=str(path)))
    return visitor.sites


def collect(root: Path) -> list[Launch]:
    sites: list[Launch] = []
    for folder in (root / "hooks", root / "scripts"):
        for path in sorted(folder.rglob("*.py")):
            sites.extend(python_starts(root, path.relative_to(root).as_posix()))
        for path in sorted(folder.rglob("*.sh")):
            sites.extend(shell_starts(path, path.relative_to(root).as_posix()))
    return sites


def load(root: Path) -> dict[str, str]:
    raw: Any = json.loads((root / INVENTORY).read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ValueError("process launch inventory must be an object")
    entries = cast(dict[str, Any], raw)
    if not all(isinstance(value, str) for value in entries.values()):
        raise ValueError("process launch inventory maps sites to policy kinds")
    return cast(dict[str, str], entries)


def check(root: Path, entries: dict[str, str]) -> list[str]:
    sites = collect(root)
    errors: list[str] = []
    for site in sites:
        kind = entries.get(site.key, "bounded-child" if site.bounded else "")
        if not kind:
            errors.append(f"unlisted launch: {site.key}")
        elif kind not in POLICIES:
            errors.append(f"unknown kind {kind}: {site.key}")
        elif site.unrecorded and not POLICIES[kind].protected and site.key not in COVERED:
            errors.append(f"detached launch without a record: {site.key}")
    errors.extend(f"stale launch: {key}" for key in sorted(entries.keys() - {site.key for site in sites}))
    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args(argv)
    errors = check(args.root, load(args.root))
    for error in errors:
        print(f"::error::{error}")
    print(f"process launch inventory: {len(errors)} errors")
    return int(bool(errors))


if __name__ == "__main__":
    raise SystemExit(main())
