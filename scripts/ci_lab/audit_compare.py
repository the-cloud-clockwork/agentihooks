"""python -m scripts.ci_lab audit-compare: cut the commit of a finished push grade again with the test times the grade
names and say whether it holds exactly those units, as the audit asks before it grades them again. It queues nothing,
stores nothing and leaves the reuse of verdicts as it is."""

import argparse
import json
import sys
from collections.abc import Mapping, Sequence
from typing import Any

from scripts.ci_lab import audit_command, lab_records, scheduler
from scripts.ci_lab.intake import slug
from scripts.ci_lab.measured_times import MeasuredTimes, copied
from scripts.ci_lab.units import Priority
from scripts.ci_lab.webhooks import DEV

__all__ = ["compare", "main", "newest"]

FIELDS = ("repo", "lane", "tier", "conclusion", "superseded", "promotion", "started_ms")


def newest(client: Any, repo: str) -> str:
    """Return the run of the push to dev whose finished grade started last. The result of an audit is stored whole as
    one string, so it is refused as a hash and passed over."""
    from scripts.storage.errors import StoreRefused

    found: list[tuple[int, str]] = []
    for key in client.scan_iter(match=f"{scheduler.GRADES}*"):
        try:
            stored = client.hmget(key, FIELDS)
        except StoreRefused:
            continue
        if None in stored:
            continue
        owner, lane, tier, conclusion, superseded, promotion, started_ms = map(json.loads, stored)
        pushed = (slug(owner), lane, tier) == (slug(repo), DEV, Priority.PROMOTION) and not (superseded or promotion)
        if pushed and conclusion in {"success", "failure"}:
            found.append((started_ms, key.removeprefix(scheduler.GRADES)))
    if not found:
        raise ValueError(f"no finished grade of a push to dev of {repo} is stored")
    return max(found)[1]


def compare(repo: str, run: str, environ: Mapping[str, str]) -> dict[str, object]:
    """Return the grade compared, how many units it holds and how many test times moved since it was cut; a grade that
    does not hold the units its own times cut is refused with the audit's own words."""
    client = lab_records.opened(environ)
    run = run or newest(client, repo)
    raw = scheduler.stored_grade(client, scheduler.GRADES + run)
    if raw is None:
        raise ValueError("audit source grade is missing")
    source = scheduler.parse_grade(raw)
    if slug(source.repo) != slug(repo):
        raise ValueError(f"grade {run} is of {source.repo}, not of {repo}")
    options = audit_command.Options(source.head, run, source.repo, "", "", 0.0)
    lab = audit_command.build(options, environ).lab
    units = lab.suite(source.head)
    objects = lab.execution.objects
    cut, now = copied(objects, source.times).seconds, MeasuredTimes(objects).of(scheduler.repository_slug(source.repo))
    return {
        "run": run,
        "head": source.head,
        "units": len(units),
        "tests": sum(unit.kind == "test" for unit in units),
        "times": source.times,
        "moved": sum(cut.get(test) != seconds for test, seconds in now.items()),
    }


def main(argv: Sequence[str], environ: Mapping[str, str]) -> int:
    """Print the comparison as JSON and return 0, or the reason a grade is refused and 2."""
    parser = argparse.ArgumentParser(prog="python -m scripts.ci_lab audit-compare")
    parser.add_argument("--run", default="")
    parser.add_argument("--repo", default=environ.get(scheduler.REPOSITORY, ""))
    args = parser.parse_args(argv)
    try:
        print(json.dumps(compare(args.repo, args.run, environ)))
    except ValueError as error:
        print(str(error), file=sys.stderr)
        return 2
    return 0
