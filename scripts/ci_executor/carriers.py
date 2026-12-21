import json
import re
import sys
from collections.abc import Collection, Mapping
from pathlib import Path
from typing import Any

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
    try:
        loaded: Any = json.loads(command)
    except ValueError as error:
        raise ValueError("A carried job context is a JSON object") from error
    if not isinstance(loaded, dict):
        raise ValueError("A carried job context is a JSON object")
    context: dict[str, object] = loaded
    job = context.get("job")
    if not isinstance(job, str) or not JOB.fullmatch(job):
        raise ValueError("A carried job context names its workflow and job")
    bound = context.get("minutes")
    if isinstance(bound, bool) or not isinstance(bound, int) or not 1 <= bound <= MINUTES:
        raise ValueError(f"A carried job runs from 1 to {MINUTES} minutes")
    return bound


def _step_id(job: str) -> str:
    return "job_" + re.sub(r"[^a-z0-9_]", "_", job)


def _declared(action: Mapping[str, Any], key: str) -> list[str]:
    declared: Mapping[str, object] = action.get(key) or {}
    return [str(name) for name in declared]


def dispatcher(jobs: Mapping[str, Mapping[str, Any]], outputs: Collection[str]) -> dict[str, Any]:
    names = sorted(jobs)
    ids = [_step_id(name) for name in names]
    if len(set(ids)) != len(ids) or any(not JOB.fullmatch(name) for name in names):
        raise ValueError("Carried jobs need distinct workflow and job names")
    produced: dict[str, list[str]] = {}
    steps: list[dict[str, Any]] = [
        {
            "name": "Refuse a job no composite carries",
            "if": "${{ !contains(fromJSON('"
            + "["
            + ",".join(json.dumps(name) for name in names)
            + "]"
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
    import yaml

    found: dict[str, dict[str, Any]] = {}
    for path in sorted((root / JOBS).glob("*/*/action.yml")):
        action: dict[str, Any] = yaml.safe_load(path.read_text()) or {}
        found[path.parent.relative_to(root / JOBS).as_posix()] = action
    return found


def text(root: Path) -> str:
    from . import OUTPUTS
    from .fixture import text as rendered

    return rendered(dispatcher(discover(root), OUTPUTS))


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
