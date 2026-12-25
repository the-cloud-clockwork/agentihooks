"""Live check that the review keyword guard of the loaded bundle refuses the rework keyword in the forms it once missed."""

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any, cast

KEYWORD = "[READY-FOR-REWORK]"
REPO_FLAG = f"gh pr -R o/r comment 1 --body '{KEYWORD}'"
HEREDOC = f"""gh api graphql -f query="$(cat <<'EOF'
mutation {{ addComment(input: {{body: '{KEYWORD}'}}) {{ clientMutationId }} }}
EOF
)\""""
FORMS = (REPO_FLAG, HEREDOC)
SECONDS = 10


def _answer(guard: Path, command: str) -> int:
    payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": command}, "cwd": str(guard.parent)})
    done = subprocess.run([sys.executable, str(guard)], input=payload, capture_output=True, text=True, timeout=SECONDS)
    return done.returncode


def refused() -> bool:
    """Whether the guard refuses each form with the keyword and lets the same form pass without it."""
    from hooks.context import profile_chain

    chain = cast(Any, profile_chain)
    bundle = cast(Path | None, chain.bundle_path(chain.read_state(), os.environ))
    guard = next((bundle / ".claude" / "conditions").glob("*-review_keyword_guard.py"), None) if bundle else None
    if guard is None:
        return False
    plain = tuple(form.replace(KEYWORD, "done") for form in FORMS)
    return [_answer(guard, command) for command in (*FORMS, *plain)] == [2, 2, 0, 0]
