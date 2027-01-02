import json
import shlex
import subprocess
from functools import partial
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from scripts.swarm import merge_queue, publish, publish_queue
from scripts.swarm.store import SwarmError

REGISTRY = ".github/input-keys.json"
WORKFLOW = "writer-lock.yml"


def _declared(root: Path, revision: str) -> dict[str, Any]:
    return json.loads(publish.git(root, "show", f"{revision}:{REGISTRY}"))["writer-lock"]


def _same(root: Path, head: str, declared: dict[str, Any], paths: list[str]) -> bool:
    try:
        if _declared(root, head) != declared:
            return False
        return (
            subprocess.run(
                ["git", "diff", "--quiet", head, "HEAD", "--", *paths], cwd=root, capture_output=True
            ).returncode
            == 0
        )
    except (SwarmError, ValueError, KeyError):
        return False


def _proof(
    root: Path, repository: tuple[str, str], branch: str, declared: dict[str, Any], paths: list[str]
) -> tuple[str, str]:
    head = publish.git(root, "rev-parse", "HEAD")
    refs = {branch, f"{branch}-{head[:12]}"}
    query = urlencode({"event": "workflow_dispatch", "per_page": 100})
    path = f"repos/{'/'.join(repository)}/actions/workflows/{WORKFLOW}/runs?{query}"
    runs = merge_queue.rest(path, partial(subprocess.run, cwd=root))["workflow_runs"]
    for run in runs:
        if run["head_branch"] not in refs or run["event"] != "workflow_dispatch":
            continue
        if not _same(root, run["head_sha"], declared, paths):
            continue
        green = run["status"] == "completed" and run["conclusion"] == "success"
        return ("green" if green else run["conclusion"] or run["status"], run["html_url"])
    return "missing", ""


def require(root: Path, base: str) -> None:
    existed = (
        subprocess.run(["git", "-C", str(root), "cat-file", "-e", f"{base}:{REGISTRY}"], capture_output=True).returncode
        == 0
    )
    if not existed and not (root / REGISTRY).is_file():
        return
    branch = publish.git(root, "branch", "--show-current")
    head = publish.git(root, "rev-parse", "HEAD")
    ref = f"{branch}-{head[:12]}"
    command = f"gh workflow run {WORKFLOW} --ref {shlex.quote(branch)}"
    following = (
        f"{command}\nIf the rebase changed the inputs, publish this head and prove it:\n"
        f"git push origin HEAD:refs/heads/{shlex.quote(ref)}\n"
        f"gh workflow run {WORKFLOW} --ref {shlex.quote(ref)}"
    )
    try:
        declared = _declared(root, "HEAD")
        previous = _declared(root, base) if existed else declared
        paths = sorted(set(declared["paths"]) | set(previous["paths"]))
        names = publish.git(root, "diff", "--name-only", "--no-renames", f"{base}...HEAD", "--", *paths)
        if not names:
            return
        repository = publish_queue.github(publish.git(root, "remote", "get-url", "origin"))
        if repository is None:
            raise SwarmError("the origin is not a GitHub repository")
        state, link = _proof(root, repository, branch, declared, paths)
        if state == "green":
            return
        reason = f"{state} writer lock proof" + (f", {link}" if link else "")
    except (SwarmError, ValueError, KeyError, TypeError) as error:
        reason = f"writer lock proof could not be read: {error}"
    raise SwarmError(f"{reason}; nothing was pushed. Land only with green proof of these inputs:\n{following}")
