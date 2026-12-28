"""Live check that the loaded bundle's guard on GitHub rules judges GraphQL calls, asked as the hook asks it."""

from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, cast

GUARD = "github_rules_guard.py"
SECONDS = 30
API = "https://api.github.com/graphql"
CHANGE = "mutation { updateRepositoryRuleset(input: {}) { clientMutationId } }"
DELETION = "mutation { deleteRepository(input: {}) { clientMutationId } }"
CREATION = "mutation { createRepositoryRuleset(input: {}) { clientMutationId } }"
READ = "{ repository { rulesets { nodes { id } } } }"
REFUSED = (
    f"gh api graphql -f query='{CHANGE}'",
    f"gh api graphql -f query='{DELETION}'",
    "gh api graphql -F query=@change.graphql",
    "cat change.graphql | gh api graphql -F query=@-",
    f"curl {API} -d '{CHANGE}'",
)
PASSED = (f"gh api graphql -f query='{READ}'", f"gh api graphql -f query='{CREATION}'")
COPIES = (
    "gh repo fork o/r",
    "curl -X POST https://api.github.com/repos/o/r/forks",
    "git push --mirror other",
)
UNRELATED = "ls"


def _runs(command: str, folder: str, seconds: float) -> list[tuple[dict[str, Any], dict[str, Any], dict[str, Any]]]:
    """Each GitHub rules guard the condition index names for the command, the call it got and how its run ended."""
    from hooks.context import conditions

    runner = cast(Any, conditions)
    call = {"tool_name": "Bash", "cwd": folder, "tool_input": {"command": command}}
    entries = runner.matching("pre", "Bash", call["tool_input"], cwd=folder)
    guards = [e for e in entries if e["source"] == "bundle" and runner.short_name(e["file"]) == GUARD]
    return [(guard, call, runner.execute(guard, "pre", call, seconds)) for guard in guards]


def judged() -> bool:
    """Whether the one guard the condition index names refuses each change and passes the read and the new ruleset."""

    def codes(command: str, folder: str) -> list[int | None]:
        return [run.get("returncode") for _, _, run in _runs(command, folder, SECONDS)]

    with TemporaryDirectory() as folder:
        (Path(folder) / "change.graphql").write_text(CHANGE)
        refused = all(codes(command, folder) == [2] for command in REFUSED)
        return refused and all(codes(command, folder) == [0] for command in PASSED)


def silence_refuses() -> bool:
    """Whether the one guard the condition index names, cut off at once, refuses each copy of a repository and
    nothing else."""
    from hooks.context import conditions

    def refusals(command: str, folder: str) -> list[bool]:
        cut_off = _runs(command, folder, 0)
        return ["error" in run and conditions.must_answer(guard, call) for guard, call, run in cut_off]

    with TemporaryDirectory() as folder:
        refused = all(refusals(command, folder) == [True] for command in COPIES)
        return refused and refusals(UNRELATED, folder) == [False]
