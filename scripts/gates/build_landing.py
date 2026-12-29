import os
from collections.abc import Mapping
from pathlib import Path

from scripts.gates.base import Call, Decision, Who
from scripts.gates.build import committed_paths, scope_decision
from scripts.gates.verdicts import Verdicts
from scripts.swarm import hold_expiry
from scripts.swarm.store import connect


class BuildLandingGate:
    name = "build-land"
    default_mode = "observe"

    def __init__(self, environ: Mapping[str, str] | None = None, *, revision: str = "HEAD") -> None:
        self.environ = os.environ if environ is None else environ
        self.revision = revision

    def matches(self, call: Call) -> bool:
        return call.tool == "Bash"

    def touched(self, call: Call, folder: Path) -> list[tuple[str, str]]:
        return committed_paths(Path(call.cwd), self.revision)

    def decide(self, call: Call, who: Who, state: Verdicts) -> Decision:
        decision = scope_decision(call, who, state, self.environ, self.touched)
        if decision.allowed or hold_expiry.live(connect().redis, "build-land"):
            return decision
        return Decision()
