import ast
import base64
import json
import subprocess
from pathlib import PurePosixPath
from urllib.parse import quote

from scripts.swarm import merge_queue
from scripts.tick.deadline import Deadline


class Sources:
    def __init__(self, repo: str, sha: str, deadline: Deadline) -> None:
        self.repo = repo
        self.sha = sha
        self.deadline = deadline
        self.trees: dict[str, ast.Module | None] = {}

    def read(self, path: str) -> ast.Module | None:
        if path not in self.trees:
            tree = None
            try:
                data = merge_queue.READER.download(
                    f"repos/{self.repo}/contents/{quote(path)}?ref={quote(self.sha, safe='')}",
                    deadline=self.deadline.child(10),
                )
                answer = json.loads(data)
                tree = ast.parse(base64.b64decode(answer["content"]).decode())
            except (OSError, subprocess.SubprocessError, ValueError, UnicodeError, KeyError, TypeError, SyntaxError):
                pass
            self.trees[path] = tree
        return self.trees[path]

    def tests(self, path: str) -> bool | None:
        if not path.startswith("tests/") or not path.endswith(".py") or PurePosixPath(path).name == "conftest.py":
            return None
        tree = self.read(path)
        if tree is None:
            return None
        return any(
            isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
            and (node.name.startswith("test_") or node.name == "runTest")
            or isinstance(node, ast.ClassDef)
            and node.name.startswith("Test")
            or isinstance(node, ast.alias)
            and (node.asname or node.name).startswith(("test_", "Test"))
            for node in ast.walk(tree)
        )

    def imported(self, helper: str, executed: set[str]) -> bool:
        target = PurePosixPath(helper).with_suffix("")
        module = ".".join(target.parts[:-1] if target.name == "__init__" else target.parts)
        for path in sorted(executed):
            if not path.startswith("tests/") or not path.endswith(".py") or path == helper:
                continue
            tree = self.read(path)
            if tree is None:
                continue
            package = PurePosixPath(path).parent.parts
            for node in ast.walk(tree):
                if isinstance(node, ast.Import) and any(alias.name == module for alias in node.names):
                    return True
                if not isinstance(node, ast.ImportFrom) or node.level > len(package):
                    continue
                prefix = ".".join(package[: len(package) - node.level + 1]) if node.level else ""
                base = ".".join(part for part in (prefix, node.module) if part)
                if base == module or any(f"{base}.{alias.name}" == module for alias in node.names):
                    return True
        return False
