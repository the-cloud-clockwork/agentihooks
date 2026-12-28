import os
from collections.abc import Mapping
from pathlib import Path

from hooks._redis import get_redis
from scripts.gates.base import Call, Decision, Who
from scripts.gates.build import _git, git_root, scope_decision
from scripts.gates.verdicts import Verdicts
from scripts.swarm import hold_expiry, naming


class BuildLandingGate:
    name = "build-landing"
    default_mode = "observe"

    def __init__(self, environ: Mapping[str, str] | None = None) -> None:
        self.environ = os.environ if environ is None else environ

    def matches(self, call: Call) -> bool:
        return call.tool == "Bash"

    def touched(self, call: Call, folder: Path) -> list[tuple[str, str]]:
        root = git_root(Path(call.cwd))
        if root is None:
            raise RuntimeError("cannot compare landing with origin/dev outside a Git repository")
        result = _git(root, "diff", "--name-only", "--no-renames", "-z", "origin/dev...HEAD", "--")
        if result.returncode:
            raise RuntimeError("cannot compare landing with origin/dev; the committed diff could not be read")
        repo = naming.repo_name(root)
        return [(repo, path) for path in result.stdout.split("\0") if path]

    def decide(self, call: Call, who: Who, state: Verdicts) -> Decision:
        if not hold_expiry.live(get_redis(), "build-landing"):
            return Decision()
        return scope_decision(call, who, state, self.environ, self.touched)
