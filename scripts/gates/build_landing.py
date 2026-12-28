from pathlib import Path

from hooks._redis import get_redis
from scripts.gates.base import Call, Decision, Who
from scripts.gates.build import BuildGate, _git, git_root
from scripts.gates.verdicts import Verdicts
from scripts.swarm import hold_expiry, naming


class BuildLandingGate(BuildGate):
    name = "build-landing"
    default_mode = "observe"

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
        return super().decide(call, who, state)
