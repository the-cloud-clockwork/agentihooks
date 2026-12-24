"""Hosted fixture of the protected executor candidate and its proof caller.

The fixture is the candidate with only its admission decision replaced by a hosted one that admits ubuntu-latest and
the run's own commit, so every recipe job runs its generated native steps on a hosted runner. The proof calls it in
sequence as a producer, a failing producer, a two leg matrix with one failing leg, a skipped caller, a carried job
that moves an artifact and a cache, a stray job no composite carries, an overdue job, a job that reaches its three
service containers, a job that reads one file back through artifacts and a cache and a job with secrets, whose body
does not run on the hosted runner, then compares every returned output and result with the expected ones. Regenerate
the executor, the fixture and the proof with --write .github/workflows.
"""

import json
import os
import re
import sys
from collections.abc import Mapping
from copy import deepcopy
from pathlib import Path
from typing import Any

from . import candidate_contract

HOSTED = "ubuntu-latest"
FIXTURE = "protected-execution-fixture.yml"
PROOF = "protected-execution-proof.yml"
EXECUTOR_NAME = "Protected execution"
FIXTURE_NAME = "Protected execution fixture"
PROOF_NAME = "Protected execution proof"
PROOF_BRANCHES = "diffcheck/protected-execution-*"
ADMIT = {
    "name": "Admit the hosted fixture runner and this run's commit",
    "id": "admit",
    "env": {"REPOSITORY": "${{ github.repository }}", "COMMIT": "${{ github.sha }}"},
    "run": 'printf \'runner=ubuntu-latest\\nrepository=%s\\ncommit=%s\\n\' "$REPOSITORY" "$COMMIT" >> "$GITHUB_OUTPUT"',
}
PRODUCER = (
    'printf \'shards=["a","b"]\\nlab_type-gate=success\\nqueue_312=%s\\n\' '
    '"$(head -c 16384 /dev/zero | tr \'\\0\' x)" >> "$GITHUB_OUTPUT"'
)
FAILING = "printf 'failed=true\\n' >> \"$GITHUB_OUTPUT\"\nexit 1"
CARRIED = "admitted context"
CARRIER = json.dumps({"job": "protected-execution-proof/carrier", "minutes": 10, "forwarded": CARRIED})
STRAY = json.dumps({"job": "protected-execution-proof/stray", "minutes": 10})
OVERDUE = json.dumps({"job": "protected-execution-proof/carrier", "minutes": 121, "forwarded": CARRIED})
REACHED = (
    "exec 3<>/dev/tcp/127.0.0.1/6381 4<>/dev/tcp/127.0.0.1/5433 5<>/dev/tcp/127.0.0.1/4318\n"
    "printf 'PING\\r\\n' >&3\n"
    "read -r -t 10 pong <&3\n"
    "printf 'scope=%s\\n' \"${pong%$'\\r'}\" >> \"$GITHUB_OUTPUT\"\n"
)
MOVED = 'read -r first second _ < cache/payload\nprintf \'restored=%s\\n\' "$first $second" >> "$GITHUB_OUTPUT"\n'
LEAKED = "printf 'legs=leaked\\n' >> \"$GITHUB_OUTPUT\""
CALLS = ("state", "failed", "matrix", "skipped", "carrier", "stray", "overdue", "services", "transfers", "credentials")
LEGS = {
    "pass": "printf 'legs=pass\\n' >> \"$GITHUB_OUTPUT\"",
    "fail": "exit 1",
}
EXPECTED = {
    ("state", "result"): "success",
    ("state", "shards"): '["a","b"]',
    ("state", "lab_type-gate"): "success",
    ("state", "queue_312"): "x" * 16384,
    ("state", "state_notes"): "first line\nsecond line",
    ("state", "state_env"): "env",
    ("state", "state_path"): "path",
    ("state", "state_scope"): "job/step",
    ("state", "state_soft"): "failure/success",
    ("state", "state_cleanup"): "env",
    ("failed", "result"): "failure",
    ("failed", "failed"): "true",
    ("failed", "state_cleanup"): "env",
    ("matrix", "result"): "failure",
    ("matrix", "legs"): "pass",
    ("skipped", "result"): "skipped",
    ("skipped", "legs"): "",
    ("carrier", "result"): "success",
    ("carrier", "forwarded"): CARRIED,
    ("carrier", "collected"): CARRIED,
    ("carrier", "hit"): "true",
    ("stray", "result"): "failure",
    ("overdue", "result"): "failure",
    ("services", "result"): "success",
    ("services", "scope"): "+PONG",
    ("transfers", "result"): "success",
    ("transfers", "restored"): "executor transfer",
    ("credentials", "result"): "success",
    ("credentials", "legs"): "",
}


def fixture_contract() -> dict[str, Any]:
    """The candidate with its admission decision and admitted runner labels replaced by hosted ones."""
    from scripts.ci_branch_lanes import LANE
    from scripts.ci_runner_trust import ADMITTED_RUNNER

    contract = candidate_contract()
    admission = contract["jobs"]["admission"]
    admission["runs-on"] = HOSTED
    admission["steps"] = [*admission["steps"][:2], deepcopy(ADMIT)]
    for job in contract["jobs"].values():
        if job["runs-on"] == ADMITTED_RUNNER:
            job["runs-on"] = HOSTED
    called = "${{ github.workflow == '" + FIXTURE_NAME + "' && "
    return {
        "name": FIXTURE_NAME,
        "on": contract["on"],
        "concurrency": {
            "group": called + LANE + " || format('protected-execution-fixture-{0}', github.run_id) }}",
            "queue": called + "'max' || 'single' }}",
        },
        "jobs": contract["jobs"],
    }


def variable(job: str, key: str) -> str:
    """The verify step env name that carries one caller's result or output."""
    return "OBSERVED_" + re.sub(r"[^A-Za-z0-9]", "_", f"{job}_{key}").upper()


def _call(recipe: str, command: str) -> dict[str, Any]:
    return {"uses": f"./.github/workflows/{FIXTURE}", "with": {"pool": "light", "recipe": recipe, "command": command}}


def proof_workflow() -> dict[str, Any]:
    """The dispatch and diffcheck push proof that calls the fixture in sequence and verifies what callers receive."""
    from scripts.ci_branch_lanes import GROUP
    from scripts.ci_runner_trust import home

    observed = {
        variable(job, key): "${{ needs." + job + "." + ("result" if key == "result" else "outputs." + key) + " }}"
        for job, key in EXPECTED
    }
    legs = [{"leg": leg, "command": command} for leg, command in LEGS.items()]
    checkout = {
        "sparse-checkout": "/scripts/__init__.py\n/scripts/gh_config.py\n/scripts/ci_runner_trust.py\n/scripts/ci_executor/\n",
        "sparse-checkout-cone-mode": False,
        "persist-credentials": False,
    }
    return {
        "name": PROOF_NAME,
        "on": {"workflow_dispatch": None, "push": {"branches": [PROOF_BRANCHES]}},
        "concurrency": {"group": GROUP, "queue": "max", "cancel-in-progress": False},
        "permissions": {"contents": "read"},
        "jobs": {
            "state": _call("state", PRODUCER),
            "failed": {"needs": "state", "if": "${{ !cancelled() }}", **_call("state", FAILING)},
            "matrix": {
                "needs": "failed",
                "if": "${{ !cancelled() }}",
                "strategy": {"fail-fast": False, "matrix": {"include": legs}},
                **_call("command", "${{ matrix.command }}"),
            },
            "skipped": {"if": "${{ false }}", **_call("state", PRODUCER)},
            "carrier": {
                "needs": "matrix",
                "if": "${{ !cancelled() }}",
                "permissions": {"actions": "read", "contents": "read"},
                **_call("job", CARRIER),
            },
            "stray": {"needs": "carrier", "if": "${{ !cancelled() }}", **_call("job", STRAY)},
            "overdue": {"needs": "stray", "if": "${{ !cancelled() }}", **_call("job", OVERDUE)},
            "services": {"needs": "overdue", "if": "${{ !cancelled() }}", **_call("services", REACHED)},
            "transfers": {"needs": "services", "if": "${{ !cancelled() }}", **_call("transfers", MOVED)},
            "credentials": {"needs": "transfers", "if": "${{ !cancelled() }}", **_call("credentials", LEAKED)},
            "verify": {
                "needs": list(CALLS),
                "if": "${{ !cancelled() }}",
                "runs-on": home("light"),
                "timeout-minutes": 5,
                "steps": [
                    {"uses": "actions/checkout@v4", "with": checkout},
                    {
                        "name": "Compare every returned output and result with the expected ones",
                        "env": observed,
                        "run": "python3 -m scripts.ci_executor.fixture",
                    },
                ],
            },
        },
    }


def workflows() -> dict[str, dict[str, Any]]:
    """Every generated workflow document by file name."""
    from scripts.ci_runner_trust import EXECUTOR_FILE

    return {
        EXECUTOR_FILE: {"name": EXECUTOR_NAME, **candidate_contract()},
        FIXTURE: fixture_contract(),
        PROOF: proof_workflow(),
    }


def text(workflow: Mapping[str, Any]) -> str:
    """The workflow file text, with the trigger key written bare so YAML readers see it as on."""
    import yaml

    return yaml.safe_dump(dict(workflow), sort_keys=False, width=sys.maxsize).replace("\n'on':\n", "\non:\n")


def write(folder: Path) -> list[Path]:
    """Regenerate every workflow file in folder and return their paths."""
    paths: list[Path] = []
    for name, workflow in workflows().items():
        path = folder / name
        path.write_text(text(workflow))
        paths.append(path)
    return paths


def _shown(value: str) -> str:
    return repr(value) if len(value) <= 80 else f"{len(value)} characters starting {value[:20]!r}"


def verify(environ: Mapping[str, str]) -> list[str]:
    """Every caller result or output in environ that differs from the expected one."""
    problems: list[str] = []
    for (job, key), expected in EXPECTED.items():
        observed = environ.get(variable(job, key), "")
        if observed != expected:
            problems.append(f"{job} {key}: expected {_shown(expected)}, observed {_shown(observed)}")
    return problems


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) == 2 and args[0] == "--write":
        write(Path(args[1]))
        return 0
    if args:
        raise ValueError("Run with no arguments to verify the proof, or with --write FOLDER to regenerate it")
    problems = verify(os.environ)
    print("\n".join(problems) or "Every returned output and result matches")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())
