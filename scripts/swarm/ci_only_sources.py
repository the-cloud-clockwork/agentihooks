import ast
import base64
import contextlib
import hashlib
import json
import re
import sys
import tomllib
from collections.abc import Callable
from importlib.util import resolve_name
from pathlib import Path, PurePosixPath
from typing import Any

import yaml

from scripts.swarm import store

LOADERS = {"import_module", "__import__", "run_module", "run_path", "spec_from_file_location", "exec", "eval"}
PATH = re.compile(r"[\w./-]+")
MODULE = re.compile(r"\b[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*\b")
JUDGE = hashlib.sha256(Path(__file__).read_bytes() + sys.version.encode()).hexdigest()
KEPT_S = 30 * 24 * 60 * 60
UNRESOLVED = (
    store.SwarmError,
    OSError,
    ValueError,
    KeyError,
    TypeError,
    AttributeError,
    ImportError,
    SyntaxError,
    yaml.YAMLError,
)


class Unread(Exception):
    """A read that GitHub did not answer, or answered without the fields asked for."""


def _tree(answer: Any) -> tuple[bool, dict[str, str], set[str]]:
    rows = answer["tree"]
    blobs = {row["path"]: row["sha"] for row in rows if row["type"] == "blob"}
    return answer["truncated"], blobs, {row["path"] for row in rows if row.get("mode") == "100755"}


def _content(answer: Any) -> bytes:
    if answer["encoding"] != "base64":
        raise ValueError("unsupported source encoding")
    return base64.b64decode(answer["content"])


class Sources:
    def __init__(self, repo: str, sha: str, read: Callable[[str], Any]) -> None:
        self.root, self.read = f"repos/{repo}/git", read
        truncated, self.blobs, self.executables = self.reply(f"trees/{sha}?recursive=1", _tree)
        if truncated:
            raise ValueError("incomplete source tree")
        self.modules = {
            path.removesuffix("/__init__.py").removesuffix(".py").replace("/", "."): path
            for path in self.blobs
            if path.endswith(".py") and not path.startswith("tests/")
        }
        self.texts: dict[str, str] = {}

    def reply[T](self, resource: str, parse: Callable[[Any], T]) -> T:
        try:
            return parse(self.read(f"{self.root}/{resource}"))
        except UNRESOLVED as exc:
            raise Unread(resource) from exc

    def text(self, path: str) -> str:
        if path not in self.texts:
            self.texts[path] = self.reply(f"blobs/{self.blobs[path]}", _content).decode()
        return self.texts[path]

    def module(self, name: str) -> set[str]:
        parts = name.split(".")
        return {
            self.modules[prefix]
            for end in range(1, len(parts) + 1)
            if (prefix := ".".join(parts[:end])) in self.modules
        }

    def references(self, text: str) -> set[str]:
        paths = {path.removeprefix("./") for path in PATH.findall(text) if path.endswith((".py", ".sh"))}
        if any(path not in self.blobs for path in paths):
            raise ValueError("unresolved script reference")
        for name in MODULE.findall(text):
            paths.update(self.module(name))
        return paths

    def dependencies(self, path: str) -> set[str]:
        text = self.text(path)
        if not path.endswith(".py"):
            if "$" in text:
                raise ValueError("unresolved shell reference")
            return self.references(text)
        tree = ast.parse(text)
        package = (
            path.removesuffix("/__init__.py").replace("/", ".")
            if path.endswith("/__init__.py")
            else path.rpartition("/")[0].replace("/", ".")
        )
        found: set[str] = set()
        aliases: set[str] = set(LOADERS)
        modules: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    found.update(self.module(alias.name))
                    if alias.name.split(".")[0] in {"importlib", "runpy"}:
                        modules.add(alias.asname or alias.name.split(".")[0])
            elif isinstance(node, ast.ImportFrom):
                name = (
                    resolve_name("." * node.level + (node.module or ""), package) if node.level else node.module or ""
                )
                found.update(self.module(name))
                for alias in node.names:
                    found.update(self.module(f"{name}.{alias.name}"))
                    if alias.name in LOADERS:
                        aliases.add(alias.asname or alias.name)
                    elif name.split(".")[0] in {"importlib", "runpy"}:
                        modules.add(alias.asname or alias.name)
            elif isinstance(node, ast.Constant) and isinstance(node.value, str):
                found.update(self.references(node.value))
        found.update(self.loads(tree, aliases, modules))
        return found

    def loads(self, tree: ast.AST, aliases: set[str], modules: set[str]) -> set[str]:
        direct = {id(node.value) for node in ast.walk(tree) if isinstance(node, ast.Attribute) and node.attr in aliases}
        calls = {id(node.func) for node in ast.walk(tree) if isinstance(node, ast.Call)}
        found: set[str] = set()
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Name)
                and node.id in modules
                and isinstance(node.ctx, ast.Load)
                and id(node) not in direct
            ):
                raise ValueError("unresolved dynamic module access")
            name = node.id if isinstance(node, ast.Name) else node.attr if isinstance(node, ast.Attribute) else ""
            if name in aliases and isinstance(getattr(node, "ctx", None), ast.Load) and id(node) not in calls:
                raise ValueError("unresolved dynamic loader alias")
            if not isinstance(node, ast.Call):
                continue
            name = (
                node.func.id
                if isinstance(node.func, ast.Name)
                else node.func.attr
                if isinstance(node.func, ast.Attribute)
                else ""
            )
            if name not in aliases:
                continue
            if (
                name in {"exec", "eval"}
                or not node.args
                or node.keywords
                or any(not isinstance(arg, ast.Constant) or not isinstance(arg.value, str) for arg in node.args)
            ):
                raise ValueError("unresolved dynamic import")
            for arg in node.args:
                if isinstance(arg, ast.Constant) and isinstance(arg.value, str):
                    found.update(self.references(arg.value))
        return found

    def walk(self, roots: set[str]) -> set[str]:
        found: set[str] = set()
        pending = set(roots)
        while pending:
            path = pending.pop()
            if path in found:
                continue
            found.add(path)
            pending.update(self.dependencies(path) - found)
        return found


def _judged(repo: str, sha: str, read: Callable[[str], Any]) -> set[str]:
    source = Sources(repo, sha, read)
    packaging = tomllib.loads(source.text("pyproject.toml"))
    scripts = packaging.get("project", {}).get("scripts", {})
    runtime = {path for target in scripts.values() for path in source.module(target.split(":")[0])}
    ci: set[str] = set()
    for path in source.blobs:
        if path.startswith(".github/workflows/") and path.endswith((".yml", ".yaml")):
            workflow = yaml.safe_load(source.text(path))
            for job in workflow.get("jobs", {}).values():
                for step in job.get("steps", []):
                    ci.update(source.references(step.get("run", "")))
    if not ci:
        return set()
    ci = source.walk(ci)
    for path in source.blobs:
        if path.startswith(("tests/", ".github/")):
            continue
        if path.endswith((".py", ".sh")) and path not in ci:
            runtime.add(path)
        elif path not in ci and (
            path in source.executables or path.endswith((".bash", ".zsh", ".js", ".ts", ".go", ".rs"))
        ):
            raise ValueError("unresolved runtime source")
        elif path.endswith((".json", ".toml", ".yaml", ".yml")) or PurePosixPath(path).name.startswith("Dockerfile"):
            runtime.update(source.references(source.text(path)))
    return ci - source.walk(runtime)


def eligible(repo: str, sha: str, read: Callable[[str], Any]) -> set[str]:
    """The sources of a commit that only CI runs, read from GitHub once and kept in the swarm store; a read that
    failed keeps nothing."""
    key, client = f"{store.PREFIX}:ci-only-sources:{JUDGE}:{repo}:{sha}", store.shared_client()
    if client is not None:
        with contextlib.suppress(*store.store_errors()):
            if (kept := client.get(key)) is not None:
                return set(json.loads(kept))
    try:
        found = _judged(repo, sha, read)
    except Unread:
        return set()
    except UNRESOLVED:
        found = set[str]()
    if client is not None:
        with contextlib.suppress(*store.store_errors()):
            client.set(key, json.dumps(sorted(found)), ex=KEPT_S)
    return found
