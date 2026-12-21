"""General job carriers for the protected executor.

A carrier recipe runs one caller job as a local composite from the admitted commit: the reviewed dispatcher at
.github/actions/protected-job selects the job composite under .github/jobs/<workflow>/<job> that the caller's JSON
context names. Each carrier holds one permission profile, the named secrets its callers pass by exact reference and,
for one carrier, the carried job services. The admission bounds the caller's minutes before any runner is allocated.
Regenerate the dispatcher with --write.
"""

import json
import re
import sys
from collections.abc import Collection, Mapping
from pathlib import Path
from typing import Any, cast

from .authority import SECRETS, Authority
from .services import OTEL_COLLECTOR, PGVECTOR, REDIS

ACTION = "./.github/actions/protected-job"
DISPATCHER = ".github/actions/protected-job/action.yml"
JOBS = ".github/jobs"
ROOT = "source"
MINUTES = 120
JOB = re.compile(r"[a-z0-9][a-z0-9-]*/[a-z0-9][a-z0-9_-]*")
TCC = frozenset({"TCC_CI_CLIENT_ID", "TCC_CI_APP_PRIVATE_KEY"})
CARRIERS: dict[str, Authority] = {
    "job": Authority("read"),
    "job_apps": Authority("read", TCC),
    "job_agenticore": Authority("read", frozenset({"AGENTICORE_APP_ID", "AGENTICORE_APP_PRIVATE_KEY"})),
    "job_sonar": Authority(
        "read",
        TCC | {"CF_ACCESS_CLIENT_ID", "CF_ACCESS_CLIENT_SECRET", "SONAR_HOST_URL", "SONAR_READ_TOKEN", "SONAR_TOKEN"},
    ),
    "job_services": Authority("read"),
    "job_pulls": Authority("read-pull-requests"),
    "job_actions_read": Authority("read-actions"),
    "job_actions_apps": Authority("read-actions", TCC),
    "job_actions": Authority("write-actions"),
    "job_docs": Authority("write-actions", frozenset({"DOCS_SANITY_KEYWORDS"})),
    "job_contents": Authority("write-contents", TCC),
    "job_dispatch": Authority("dispatch"),
    "job_issues": Authority("write-issues"),
    "job_packages": Authority("write-packages"),
}
SERVED = {"job_services": (OTEL_COLLECTOR, PGVECTOR, REDIS)}


def minutes(command: str) -> int:
    """The admitted minutes of one carried job context; refuse a context that names no job or no bounded budget."""
    try:
        context: object = json.loads(command)
    except ValueError as error:
        raise ValueError("A carried job context is a JSON object") from error
    if not isinstance(context, dict):
        raise ValueError("A carried job context is a JSON object")
    fields = cast(dict[str, Any], context)
    job = fields.get("job")
    if not isinstance(job, str) or not JOB.fullmatch(job):
        raise ValueError("A carried job context names its workflow and job")
    bound = fields.get("minutes")
    if type(bound) is not int or not 1 <= bound <= MINUTES:
        raise ValueError(f"A carried job runs from 1 to {MINUTES} minutes")
    return bound


def _step_id(job: str) -> str:
    return "job_" + re.sub(r"[^A-Za-z0-9_]", "_", job)


def _declared(action: Mapping[str, Any], key: str) -> list[str]:
    return [str(name) for name in cast(Mapping[str, Any], action.get(key) or {})]


def dispatcher(jobs: Mapping[str, Mapping[str, Any]], outputs: Collection[str]) -> dict[str, Any]:
    """The dispatcher composite that runs exactly the job composite its context names, with the secrets that job
    declares and the declared outputs of whichever job ran."""
    names = sorted(jobs)
    ids = [_step_id(name) for name in names]
    if len(set(ids)) != len(ids) or any(not JOB.fullmatch(name) for name in names):
        raise ValueError("Carried jobs need distinct workflow and job names")
    produced: dict[str, list[str]] = {}
    steps: list[dict[str, Any]] = [
        {
            "name": "Refuse a job no composite carries",
            "if": "${{ !contains(fromJSON('"
            + json.dumps(names, separators=(",", ":"))
            + "'), fromJSON(inputs.context).job) }}",
            "shell": "bash",
            "env": {"JOB": "${{ fromJSON(inputs.context).job }}"},
            "run": 'echo "::error::No protected job composite carries $JOB"\nexit 1',
        }
    ]
    for name, step in zip(names, ids):
        action = jobs[name]
        held = [secret for secret in _declared(action, "inputs") if secret != "context"]
        if not set(held) <= SECRETS:
            raise ValueError(f"{name}: a job composite takes its context and named secrets only")
        for output in _declared(action, "outputs"):
            if output not in outputs:
                raise ValueError(f"{name}: output {output} is not one the protected executor returns")
            produced.setdefault(output, []).append(step)
        steps.append(
            {
                "id": step,
                "if": f"${{{{ fromJSON(inputs.context).job == '{name}' }}}}",
                "uses": f"./{ROOT}/{JOBS}/{name}",
                "with": {"context": "${{ inputs.context }}"}
                | {secret: "${{ inputs." + secret + " }}" for secret in held},
            }
        )
    return {
        "name": "Protected job",
        "description": "Runs the one caller job composite the admitted context names.",
        "inputs": {"context": {"required": True}}
        | {secret: {"required": False, "default": ""} for secret in sorted(SECRETS)},
        "outputs": {
            output: {
                "value": "${{ " + " || ".join(f"steps.{step}.outputs.{output}" for step in produced[output]) + " }}"
            }
            for output in sorted(produced)
        },
        "runs": {"using": "composite", "steps": steps},
    }


def discover(root: Path) -> dict[str, dict[str, Any]]:
    """Every job composite under .github/jobs by its workflow and job name."""
    import yaml

    return {
        path.parent.relative_to(root / JOBS).as_posix(): cast(dict[str, Any], yaml.safe_load(path.read_text()) or {})
        for path in sorted((root / JOBS).glob("*/*/action.yml"))
    }


def text(root: Path) -> str:
    import yaml

    from . import OUTPUTS

    document = dispatcher(discover(root), OUTPUTS)
    return yaml.safe_dump(document, sort_keys=False, width=sys.maxsize)


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    root = Path(".")
    if args == ["--write"]:
        (root / DISPATCHER).parent.mkdir(parents=True, exist_ok=True)
        (root / DISPATCHER).write_text(text(root))
        return 0
    if args:
        raise ValueError("Run with --write to regenerate the dispatcher, or with no arguments to check it")
    current = (root / DISPATCHER).read_text() == text(root)
    print("The dispatcher carries every job composite" if current else f"{DISPATCHER} is stale; run --write")
    return 0 if current else 1


if __name__ == "__main__":
    raise SystemExit(main())
