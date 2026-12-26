"""Live check that a landing of only Semgrep rules, test retirements and rulings on mutants closes without a fresh
session check, and that one which also changes code a session runs does not, asked of the installed done gate over a
made up pull request."""

from typing import Any

RULES = (
    ".semgrep/features/probe.yml",
    ".semgrep-guards/probe.yml",
    ".semgrep-incidents/probe.py",
    "test-retirements/probe.json",
    "mutation-clearances/probe.json",
)
RUN = ("hooks/probe.py", "scripts/ci_mutation/scope.py")


def closes() -> bool:
    """Whether the gate finds nothing a session shows in the rules, and names each run file that lands beside them."""
    from scripts.swarm import done_gate

    def seen(*names: str) -> str:
        def read(_path: str) -> Any:
            return [{"filename": name} for name in names]

        return done_gate.visible_change({"id": "t-probe"}, "o/r", "1", read)

    return not seen(*RULES) and all(seen(*RULES, name) == name for name in RUN)
