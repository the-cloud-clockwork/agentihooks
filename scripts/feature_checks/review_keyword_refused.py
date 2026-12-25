"""Live check that the review keyword guard of the loaded bundle refuses the rework keyword in the forms it once missed."""

import json
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any, cast

KEYWORD = "[READY-FOR-REWORK]"
REPO_FLAG = f"gh pr -R o/r comment 1 --body '{KEYWORD}'"
MUTATION = f"mutation {{ addComment(input: {{body: '{KEYWORD}'}}) {{ clientMutationId }} }}"
HEREDOC = f"""gh api graphql -f query="$(cat <<'EOF'
{MUTATION}
EOF
)\""""
SPLIT = f"gh pr comment 1 \\\n  --body '{KEYWORD}'"
QUERY_FILE = 'gh api graphql -f query="$(cat query.graphql)"'
VARIABLE = f'Q="{MUTATION}"; gh api graphql -f query="$Q"'
FORMS = (REPO_FLAG, HEREDOC, SPLIT, QUERY_FILE, VARIABLE)
SECONDS = 10


def _answers(guard: Path, word: str) -> set[int]:
    """The exit codes of the guard for every form with the keyword replaced by the word."""
    with TemporaryDirectory() as folder:
        Path(folder, "query.graphql").write_text(MUTATION.replace(KEYWORD, word))
        return {_answer(guard, form.replace(KEYWORD, word), folder) for form in FORMS}


def _answer(guard: Path, command: str, folder: str) -> int:
    payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": command}, "cwd": folder})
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
    return _answers(guard, KEYWORD) == {2} and _answers(guard, "done") == {0}
