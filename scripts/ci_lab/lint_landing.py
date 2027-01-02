import ast
import json
import os
import re
import tomllib
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, cast
from urllib.error import HTTPError

import yaml

from scripts.ci_lab import contract, static_gates
from scripts.ci_lab.head_bases import promoted
from scripts.ci_lab.mutation_build import contents
from scripts.ci_lab.remote import checkout
from scripts.swarm import git_https, publish, stack
from scripts.swarm.store import SwarmError

WORKFLOW = ".github/workflows/test.yml"
REGISTRY = ".github/input-keys.json"
CONFIG = "pyproject.toml"
RULE_SUFFIXES = frozenset({".toml", ".lock", ".sh", ".yaml", ".yml"})


def _tree(root: Path, ref: str) -> dict[str, str]:
    files: dict[str, str] = {}
    for entry in publish.git(root, "ls-tree", "-rz", ref).split("\0"):
        if entry:
            metadata, path = entry.split("\t", 1)
            mode, kind, blob = metadata.split()
            if kind == "blob" and mode != "120000":
                files[path] = blob
    return files


def _imports(node: ast.AST, module: str, package: bool) -> set[str]:
    found: set[str] = set()
    for part in ast.walk(node):
        if isinstance(part, ast.Import):
            found.update(alias.name for alias in part.names)
        elif isinstance(part, ast.ImportFrom):
            names = module.split(".")
            keep = len(names) - part.level + package if part.level else 0
            anchor = ".".join([*names[:keep], *filter(None, [part.module])])
            found.update((anchor, *(f"{anchor}.{alias.name}" for alias in part.names)))
    return found


def _closure(root: Path, files: Mapping[str, str], modules: set[str]) -> tuple[set[str], set[str]]:
    pending = modules | {f"{module}.__main__" for module in modules}
    seen: set[str] = set()
    paths: set[str] = set()
    data: set[str] = set()
    while pending:
        batch: dict[str, str] = {}
        for module in pending - seen:
            seen.add(module)
            source = module.replace(".", "/")
            for path in (f"{source}/__init__.py", f"{source}.py"):
                if path in files:
                    batch[path] = module
                    break
        pending = {module.rpartition(".")[0] for module in seen if "." in module} - seen
        sources = contents(root, {path: files[path] for path in batch})
        for path, module in batch.items():
            parsed = ast.parse(sources[path])
            paths.add(path)
            pending.update(_imports(parsed, module, path.endswith("/__init__.py")) - seen)
            data.update(
                node.value
                for node in ast.walk(parsed)
                if isinstance(node, ast.Constant)
                and isinstance(node.value, str)
                and node.value.endswith(".json")
                and node.value in files
            )
    return paths, data


def _constraints(text: str, installed: set[str]) -> dict[str, str]:
    records: dict[str, list[str]] = {}
    current = ""
    for line in text.splitlines():
        found = re.match(r"^([A-Za-z0-9][\w.-]*)(?:\[[^]]+\])?(?=[<>=!~])", line)
        if found:
            current = re.sub(r"[-_.]+", "-", found[1].lower())
            records[current] = [line]
        elif current and line.strip() and not line.lstrip().startswith("#"):
            records[current].append(line.strip())
    return {name: "\n".join(lines) for name, lines in records.items() if name in installed}


def _rules(root: Path, ref: str) -> tuple[set[str], set[str], dict[str, Any]]:
    files = _tree(root, ref)
    selected = {
        path: blob
        for path, blob in files.items()
        if path in (WORKFLOW, REGISTRY, CONFIG) or path.startswith(".github/workflows/")
    }
    source = contents(root, selected)
    workflow: dict[str, Any] = yaml.safe_load(source.get(WORKFLOW, b"")) or {}
    lint: dict[str, Any] | None = workflow.get("jobs", {}).get("lint")
    policy: dict[str, Any] = {
        WORKFLOW: {"lint": lint, "env": workflow.get("env"), "defaults": workflow.get("defaults")},
        CONFIG: tomllib.loads(source.get(CONFIG, b"").decode()).get("tool", {}).get("ruff", {}),
    }
    if lint is None:
        return set(), set(), policy
    registry = json.loads(source.get(REGISTRY, b"{}"))
    policy[REGISTRY] = {key: value for key, value in registry.items() if key.startswith("lint/")}
    reusable: dict[str, dict[str, Any]] = {
        Path(path).name: yaml.safe_load(text) or {}
        for path, text in source.items()
        if path.startswith(".github/workflows/")
    }
    if "uses" in lint:
        called = str(lint["uses"]).removeprefix("./")
        policy[called] = reusable.get(Path(called).name)
    gates = static_gates.discover(json.dumps({"jobs": {"lint": lint}}), registry, reusable)
    modules = {module for gate in gates for module in gate.modules}
    paths, data = _closure(root, files, modules)
    command = json.dumps(lint)
    mentioned = {path for path in files if Path(path).suffix in RULE_SUFFIXES and path in command}
    pins = re.findall(r"(?:^|\s)([A-Za-z0-9][\w.-]*)(?:\[[^]]+\])?==[^\s]+", str(lint))
    installed = {re.sub(r"[-_.]+", "-", name.lower()) for name in pins}
    locks = contents(root, {path: files[path] for path in mentioned if path.endswith(".lock")})
    policy.update({path: _constraints(text.decode(), installed) for path, text in locks.items()})
    paths.update(mentioned - policy.keys())
    return paths, data, policy


def changed(root: Path, promoted: str, previous: str = "origin/dev") -> tuple[str, ...]:
    touched = set(publish.git(root, "diff", "--name-only", "--no-renames", previous, "HEAD").splitlines())
    if not touched:
        return ()
    old = _rules(root, previous)
    new = _rules(root, "HEAD")
    protected = old if promoted == previous else _rules(root, promoted)
    rules = old[0] | new[0] | protected[0]
    rules.update(path for path in old[2].keys() | new[2].keys() if old[2].get(path) != new[2].get(path))
    affected = touched & rules
    return tuple(sorted(affected | (touched & (old[1] | new[1] | protected[1])))) if affected else ()


def _unserved(lint: Mapping[str, Any]) -> bool:
    raw = lint.get("outcomes")
    if not isinstance(raw, dict):
        return False
    counts = cast(dict[str, Any], raw)
    if not counts.get("unserved"):
        return False
    return all(
        type(count) is int and count >= 0 and (count == 0 or outcome in {"passed", "unserved"})
        for outcome, count in counts.items()
    )


def _conclusions(grades: Sequence[Mapping[str, Any]], repo: str, head: str, base: str) -> set[str | None]:
    conclusions: set[str | None] = set()
    for grade in grades:
        if (
            stack.repo_key(str(grade.get("repo", ""))) != stack.repo_key(repo)
            or grade.get("head") != head
            or grade.get("base") != base
            or grade.get("grader") != base
            or grade.get("graded_commit", head) != head
            or grade.get("expired")
            or grade.get("superseded")
            or grade.get("refusal")
            or "lint" in grade.get("refused_checks", {})
        ):
            continue
        lint = grade.get("checks", {}).get("lint", {})
        if lint.get("status") != "completed":
            conclusions.add("pending")
        else:
            conclusion = lint.get("conclusion")
            conclusions.add("unserved" if conclusion == "failure" and _unserved(lint) else conclusion)
    return conclusions


def verdict(grades: Sequence[Mapping[str, Any]], repo: str, head: str, base: str) -> str:
    conclusions = _conclusions(grades, repo, head, base)
    if "failure" in conclusions:
        return "failure"
    return "success" if "success" in conclusions else "pending"


def _publish_head(root: Path, head: str) -> None:
    branch = publish.require_branch(publish.git(root, "symbolic-ref", "--quiet", "--short", "HEAD"))
    prefix = f"refs/heads/{branch}-"
    refs = {
        line.rsplit("\t", 1)[-1]
        for line in publish.git(root, "ls-remote", "--heads", "origin", f"{prefix}*").splitlines()
    }
    number = 1
    while f"{prefix}{number}" in refs:
        number += 1
    pushed = git_https.run(["git", "push", "origin", f"{head}:{prefix}{number}"], cwd=root)
    if pushed.returncode:
        raise SwarmError("GitHub refused publication of the exact lint head; no lab grade requested and nothing landed")


def _grade_ref(root: Path, head: str, base: str, retry: bool) -> str:
    ref = f"refs/grade/lint-landing/{base}/{head}"
    if not retry:
        return ref
    refs = {
        line.rsplit("\t", 1)[-1]
        for line in publish.git(root, "ls-remote", "--refs", checkout.REMOTE, f"{ref}-retry-*").splitlines()
    }
    for attempt in (1, 2):
        candidate = f"{ref}-retry-{attempt}"
        if candidate not in refs:
            return candidate
    raise SwarmError("protected lint compatibility remains unserved after requesting it twice; nothing landed")


def request(root: Path, head: str, base: str, *, retry: bool = False) -> None:
    if not checkout.carry(checkout.at(root), os.environ):
        raise SwarmError(f"lint compatibility needs {checkout.URL_ENV} naming this repository's lab remote")
    ref = _grade_ref(root, head, base, retry)
    _publish_head(root, head)
    pushed = git_https.run(
        ["git", "push", "-o", f"base={base}", checkout.REMOTE, f"{head}:{ref}"],
        cwd=root,
    )
    if pushed.returncode:
        raise SwarmError("the lab refused the lint compatibility grade request; nothing landed")


def check(root: Path, slug: str) -> str | None:
    try:
        base = promoted(publish.git(root, "log", "-1", "--format=%B", "origin/main"))
    except (SwarmError, ValueError) as exc:
        if not changed(root, "origin/dev"):
            return
        raise SwarmError(f"cannot establish the promoted lint grader: {exc}") from exc
    try:
        affected = changed(root, base)
        if not affected:
            return
        head = publish.git(root, "rev-parse", "HEAD")
        repo = stack.repo_key(publish.git(root, "remote", "get-url", "origin"))
        lab = os.environ.get(contract.LAB_URL, "")
        if not lab:
            return f"lab grade unknown: {contract.LAB_URL} is unset; no grade address configured"
        url = contract.grade_url(lab, head)
        try:
            grades = publish.lab_grades(url)
        except SwarmError as exc:
            if not isinstance(exc.__cause__, OSError) or isinstance(exc.__cause__, HTTPError):
                raise
            return f"lab grade unknown at {url}: {exc.__cause__}"
        conclusion = verdict(grades, repo, head, base)
    except (ValueError, KeyError, SyntaxError) as exc:
        raise SwarmError(f"cannot establish protected lint compatibility: {exc}") from exc
    if conclusion == "failure":
        names = ", ".join(affected)
        raise SwarmError(
            f"protected lab lint refuses this rule transition ({names}); "
            "land the rule with source and data accepted by both checkers, wait for its release, "
            "then land the data and source that need the new rule"
        )
    if conclusion == "pending":
        unserved = _conclusions(grades, repo, head, base) == {"unserved"}
        if unserved:
            request(root, head, base, retry=True)
        else:
            request(root, head, base)
        reason = " (unserved units; requested again)" if unserved else ""
        raise SwarmError(
            f"protected lint compatibility is pending at {url}#lint{reason}; wait for lint, then run land again"
        )
