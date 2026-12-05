from typing import Any

from scripts.ci_branch_lanes import LANE

from . import recipe
from .steps import render_steps

COMMANDS = {
    "toolchain": """python --version
python -c 'import sys; assert sys.version_info[:2] == (3, 12)'
uv --version | grep -E '^uv 0\\.12\\.23([[:space:]]|$)'
helm version --short | grep '^v3.18.6'
docker buildx inspect --bootstrap
""",
    "comparison": """test "$(git -C ../head rev-parse HEAD)" = "$ADMITTED"
test "$(git -C ../base rev-parse HEAD)" = "$BASE"
test "$(git -C ../protected rev-parse HEAD)" = "$PROTECTED"
test "$(git -C ../head config --get remote.origin.partialclonefilter)" = "blob:none"
test "$(git -C ../base rev-list --count HEAD)" -le 2
test "$(git -C ../protected config --get core.sparseCheckout)" = "true"
if git -C ../head config --name-only --get-regexp 'http.*extraheader'; then exit 1; fi
printf 'admitted=%s base=%s protected=%s\\n' "$ADMITTED" "$BASE" "$PROTECTED"
""",
    "composites": """test "$(cat "$RUNNER_TEMP/executor-admitted.txt")" = "$(printf 'admitted\\n%s' "$ADMITTED")"
test "$(cat "$RUNNER_TEMP/executor-protected.txt")" = "$(printf 'protected\\n%s' "$PROTECTED")"
cat "$RUNNER_TEMP/executor-admitted.txt" "$RUNNER_TEMP/executor-protected.txt"
""",
}
REVISIONS = """python3 - <<'PY'
import os
import re
from pathlib import Path

with Path(os.environ["GITHUB_OUTPUT"]).open("a") as output:
    for key in ("commit", "base"):
        value = os.environ[key.upper()]
        assert re.fullmatch("[0-9a-f]{40}", value)
        output.write(f"{key}={value}\\n")
PY
"""


def _proof_job(name: str) -> dict[str, Any]:
    steps = render_steps(recipe(name))
    steps[-1]["env"] = {
        "COMMAND": COMMANDS[name],
        "ADMITTED": "${{ needs.admission.outputs.commit }}",
        "BASE": "${{ needs.admission.outputs.base }}",
        "PROTECTED": "${{ job.workflow_sha }}",
    }
    return {"needs": "admission", "runs-on": "ubuntu-latest", "timeout-minutes": 15, "steps": steps}


def proof_contract() -> dict[str, Any]:
    return {
        "name": "Native executor recipe proof",
        "on": {
            "workflow_call": {"inputs": {name: {"type": "string", "required": True} for name in ("commit", "base")}}
        },
        "permissions": {"contents": "read"},
        "concurrency": {
            "group": "${{ github.workflow == 'Native executor recipe proof' && "
            + LANE
            + " || format('executor-recipes-{0}', github.run_id) }}",
            "queue": "${{ github.workflow == 'Native executor recipe proof' && 'max' || 'single' }}",
            "cancel-in-progress": False,
        },
        "jobs": {
            "admission": {
                "runs-on": "ubuntu-latest",
                "timeout-minutes": 5,
                "outputs": {
                    "repository": "${{ github.repository }}",
                    "commit": "${{ steps.revisions.outputs.commit }}",
                    "base": "${{ steps.revisions.outputs.base }}",
                },
                "steps": [
                    {
                        "id": "revisions",
                        "env": {
                            "COMMIT": "${{ inputs.commit }}",
                            "BASE": "${{ inputs.base }}",
                        },
                        "run": REVISIONS,
                    }
                ],
            },
            **{name: _proof_job(name) for name in COMMANDS},
        },
    }
