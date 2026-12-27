"""The folders the CI lab writes in its bucket, and python -m scripts.ci_lab folders, which reads the live expiry
rules of that bucket and names each rule that expires no folder of the lab."""

import sys
from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from scripts.ci_lab.objects import ROOT

__all__ = ["FOLDERS", "main", "matched"]

NAMES = (
    "cut-times",
    "flakes",
    "grades",
    "heads",
    "manifests",
    "mutant",
    "shadow",
    "static",
    "stats",
    "stats-records",
    "test",
    "times",
    "uploads",
)
FOLDERS = tuple(f"{ROOT}{name}/" for name in NAMES)
NO_RULES = "NoSuchLifecycleConfiguration"


def _prefix(rule: Mapping[str, Any]) -> str:
    """Return the prefix a lifecycle rule expires, empty for the whole bucket."""
    chosen = rule.get("Filter", {})
    return chosen.get("And", chosen).get("Prefix", rule.get("Prefix", ""))


def matched(rules: Iterable[Mapping[str, Any]]) -> list[tuple[str, tuple[str, ...]]]:
    """Return the prefix of each rule that is not disabled with the lab folders it expires objects of."""
    prefixes = [_prefix(rule) for rule in rules if rule.get("Status") != "Disabled"]
    return [
        (prefix, tuple(name for name in FOLDERS if name.startswith(prefix) or prefix.startswith(name)))
        for prefix in prefixes
    ]


def _rules(environ: Mapping[str, str]) -> list[dict[str, Any]]:
    """Return the live expiry rules of the bucket the environment names, none when it has none."""
    from botocore.exceptions import ClientError  # pyright: ignore[reportMissingTypeStubs]

    from scripts.ci_lab import scheduler

    store = scheduler.storage(environ)
    try:
        return store.client.get_bucket_lifecycle_configuration(Bucket=store.bucket)["Rules"]
    except ClientError as error:
        if error.response["Error"]["Code"] != NO_RULES:
            raise
        return []


def main(argv: Sequence[str], environ: Mapping[str, str]) -> int:
    """Print the lab folders each live rule expires and return 1 when a rule has none."""
    if argv:
        sys.stderr.write("usage: python -m scripts.ci_lab folders\n")
        return 2
    try:
        found = matched(_rules(environ))
    except KeyError as error:
        sys.stderr.write(f"missing setting {error.args[0]}\n")
        return 2
    for prefix, names in found:
        said = f"expires {', '.join(names)}" if names else "no folder of the lab"
        sys.stdout.write(f"{prefix or 'whole bucket'}: {said}\n")
    if not found:
        sys.stdout.write("the bucket has no expiry rules\n")
    return int(not all(names for _, names in found))
