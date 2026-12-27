"""Live check that a Tests run started on a branch takes the newest measured ancestor of a base without a measured run,
ends its selection red when there is none, and then starts no unit shard, while the gate on dev keeps its own answer.
The lookup step of this checkout's workflow is played against a made up GitHub."""

import json
import os
import re
import subprocess
import tempfile
from pathlib import Path
from typing import Any

import yaml

ROOT = Path(__file__).resolve().parents[2]
LOOKUP = "Find the dev push run of the dispatched base"
LATER, BASE, NEAR, FAR, HEAD, TIP = (letter * 40 for letter in "abcdef")
ANCESTRY = (BASE, NEAR, FAR)
REASON = "no test shard starts"
GH = """gh() {
  local body
  case "$2" in
    */compare/*) body='{"status": "ahead"}' ;;
    */actions/runs/*/artifacts*) body=$(jq -n --arg name "${2##*name=}" '{artifacts: [{name: $name, expired: false}]}') ;;
    */jobs*) body=$(jq -c .jobs <<< "$GITHUB") ;;
    */actions/artifacts*) body=$(jq -c .published <<< "$GITHUB") ;;
    *"/runs?"*page=[23]) body='{"workflow_runs": []}' ;;
    *"/runs?"*) body=$(jq -c .gates <<< "$GITHUB") ;;
    */commits/*) body=$(jq -n --arg sha "$BASE" '{sha: $sha}') ;;
  esac
  jq -r "${@: -1}" <<< "$body"
}
git() {
  case "$*" in
    *" fetch "*" $BASE") fetched=yes ;;
    *" rev-list "*) [[ -z "$fetched" ]] || jq -r '.history[]' <<< "$GITHUB" ;;
  esac
}
"""


def _measured() -> dict[str, Any]:
    """The jobs of a run that measured its commit."""
    publishing = ("Compute the coverage baseline", "Publish the passed dev coverage baseline")
    steps = [{"name": name, "conclusion": "success"} for name in publishing]
    baseline = {"name": "coverage-baseline", "conclusion": "success", "steps": steps}
    return {"jobs": [{"name": "unit (3.12, 1)", "conclusion": "success"}, baseline]}


def looked_up(root: Path, measured: tuple[str, ...], branch: str = "feature") -> tuple[str, str]:
    """The commit the lookup of the checkout at the root takes for a base when only these commits are measured, newest
    first, or nothing, and what it says. Every gate run is on a later commit than the one its title says it grades."""
    workflow = yaml.safe_load((root / ".github/workflows/test.yml").read_text())
    [script] = [step["run"] for step in workflow["jobs"]["select"]["steps"] if step.get("name") == LOOKUP]
    gates = [
        {"id": at, "event": "workflow_dispatch", "head_sha": TIP, "display_title": f"Tests of {commit} since {FAR}"}
        for at, commit in enumerate(measured, 1)
    ]
    published = [{"expired": False, "workflow_run": {"id": gate["id"], "head_branch": "dev"}} for gate in gates]
    github = {
        "jobs": _measured(),
        "gates": {"workflow_runs": gates},
        "published": {"artifacts": published},
        "history": ANCESTRY,
    }
    with tempfile.TemporaryDirectory() as folder:
        output = Path(folder) / "output"
        output.touch()
        run = {"GITHUB_REPOSITORY": "o/r", "GITHUB_REF_NAME": branch, "GITHUB_OUTPUT": str(output)}
        run |= {"GITHUB_SERVER_URL": "https://github.invalid", "RUNNER_TEMP": folder}
        env = {**os.environ, **run, "BASE": BASE, "GRADED": HEAD, "GITHUB": json.dumps(github)}
        ended = subprocess.run(["bash", "-e", "-c", GH + script], env=env, capture_output=True, text=True, timeout=30)
        taken = re.search(r"^sha=(\w+)$", output.read_text(), re.MULTILINE)
    return (taken[1] if taken and ended.returncode == 0 else ""), ended.stdout


def shards_start(root: Path, event: str, ref: str, selection: str) -> bool:
    """Whether the unit job of the checkout at the root keeps a shard for a run of the event on the ref whose selection
    ended so."""
    jobs = yaml.safe_load((root / ".github/workflows/test.yml").read_text())["jobs"]
    known = {"github.event_name": event, "github.ref": ref, "needs.select.result": selection}
    matrix = jobs["unit"]["strategy"]["matrix"]
    for entry in matrix["exclude"]:
        if set(entry) != {"python-version"}:
            continue
        parts = str(entry["python-version"]).removeprefix("${{ ").split(" && ")
        terms = [part.split(" ") for part in parts if " == " in part or " != " in part]
        if terms and all((f"'{known.get(name)}'" == value) is (sign == "==") for name, sign, value in terms):
            return False
    return True


def stops(root: Path = ROOT) -> bool:
    """Whether the lookup and the unit shards of the checkout at the root behave as described above."""
    direct = looked_up(root, (LATER, BASE, NEAR))[0] == BASE
    nearest = looked_up(root, (LATER, FAR, NEAR))[0] == NEAR
    none, said = looked_up(root, (LATER,))
    gate, told = looked_up(root, (NEAR,), "dev")
    red = not none and REASON in said and not gate and REASON not in told
    branch = ("workflow_dispatch", "refs/heads/feature")
    kept = shards_start(root, *branch, "success") and shards_start(
        root, "workflow_dispatch", "refs/heads/dev", "failure"
    )
    return direct and nearest and red and kept and not shards_start(root, *branch, "failure")
