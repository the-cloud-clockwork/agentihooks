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


def judged() -> bool:
    """Whether the one guard the condition index names refuses each change and passes the read and the new ruleset."""
    from hooks.context import conditions

    runner = cast(Any, conditions)

    def codes(command: str, folder: str) -> list[int | None]:
        call = {"tool_name": "Bash", "cwd": folder, "tool_input": {"command": command}}
        entries = runner.matching("pre", "Bash", call["tool_input"], cwd=folder)
        guards = [e for e in entries if e["source"] == "bundle" and runner.short_name(e["file"]) == GUARD]
        return [runner.execute(guard, "pre", call, SECONDS).get("returncode") for guard in guards]

    with TemporaryDirectory() as folder:
        (Path(folder) / "change.graphql").write_text(CHANGE)
        refused = all(codes(command, folder) == [2] for command in REFUSED)
        return refused and all(codes(command, folder) == [0] for command in PASSED)
