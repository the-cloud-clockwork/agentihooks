import argparse
import json
import re
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, cast

import yaml

from scripts.ci_executor.authority import (
    LAB_FLAKE_SECRETS,
    SECRETS,
    TOKEN,
    contract_problems,
    lab_flakes_allowed,
    profile_of,
)
from scripts.ci_runner_trust import EXECUTOR_FILE

PUBLIC = "anton-oss"
OWN = {
    "test.yml/flake-budget": LAB_FLAKE_SECRETS,
    "access-audit.yml/audit": frozenset({"NTFY_WRITER_PASSWORD"}),
    "changelog.yml/explain": frozenset({"CHANGELOG_LITELLM_KEY"}),
}
REFERENCE = re.compile(r"\bsecrets\.([A-Za-z_][A-Za-z0-9_]*)", re.IGNORECASE)


@dataclass(frozen=True)
class Holding:
    job: str
    declared: bool
    profile: str | None
    secrets: tuple[str, ...]
    lab_export: bool = False


def _holding(key: str, job: dict[Any, Any], inherited: object) -> Holding:
    secrets = sorted(set(cast(list[str], REFERENCE.findall(json.dumps(job, default=str)))))
    return Holding(
        key,
        "permissions" in job,
        profile_of(job.get("permissions", inherited)),
        tuple(secrets),
        lab_flakes_allowed(key, job),
    )


def inventory(workflows: Mapping[str, Mapping[Any, Any]]) -> list[Holding]:
    holdings: list[Holding] = []
    for file, workflow in sorted(workflows.items()):
        jobs = workflow.get("jobs")
        for name, job in (cast(dict[Any, Any], jobs) if isinstance(jobs, dict) else {}).items():
            if isinstance(job, dict) and PUBLIC in json.dumps(cast(dict[Any, Any], job).get("runs-on"), default=str):
                holdings.append(_holding(f"{file}/{name}", cast(dict[Any, Any], job), workflow.get("permissions")))
    return holdings


def coverage_problems(holdings: Sequence[Holding]) -> list[str]:
    problems: list[str] = []
    for holding in holdings:
        if holding.profile is None:
            problems.append(f"{holding.job}: its permissions have no protected profile")
        problems += [
            f"{holding.job}: {secret} is outside the named secret catalogue"
            for secret in holding.secrets
            if (secret in LAB_FLAKE_SECRETS and not holding.lab_export)
            or (secret not in SECRETS and secret != TOKEN and secret not in OWN.get(holding.job, ()))
        ]
    return problems


def _lines(holdings: Sequence[Holding], problems: Sequence[str]) -> list[str]:
    beyond = [holding for holding in holdings if holding.profile != "read"]
    profiles = Counter(holding.profile for holding in holdings if holding.profile is not None)
    named = {secret for holding in holdings for secret in holding.secrets} - {TOKEN}
    summary = (
        f"Execution authority: {len(holdings)} public jobs, {len(beyond)} beyond the read profile, "
        f"{sum(holding.declared for holding in beyond)} with their own permissions, {len(profiles)} profiles, "
        f"{sum(bool(holding.secrets) for holding in holdings)} secret consumers, {len(named)} named secrets, "
        f"{len(problems)} problems"
    )
    return [
        summary,
        *(f"{profile}: {count} public jobs" for profile, count in sorted(profiles.items())),
        *(f"::error::{problem}" for problem in problems),
    ]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--root", type=Path, default=Path("."))
    root = cast(Path, parser.parse_args(argv).root)
    workflows = {
        path.name: cast(dict[Any, Any], yaml.safe_load(path.read_text()) or {})
        for path in sorted((root / ".github/workflows").iterdir())
        if path.suffix in (".yml", ".yaml")
    }
    holdings = inventory(workflows)
    problems = coverage_problems(holdings)
    if EXECUTOR_FILE in workflows:
        problems += contract_problems(workflows[EXECUTOR_FILE])
    print("\n".join(_lines(holdings, problems)))
    return int(bool(problems))


if __name__ == "__main__":
    raise SystemExit(main())
