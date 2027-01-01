"""The repository delivery.yaml lab block, the cutover skip list and the scheduler runtime config schema."""

import argparse
import json
import sys
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any, cast

import jsonschema
import yaml

from scripts.ci_lab import static_exclusions, static_gates
from scripts.ci_lab.units import Priority

DELIVERY = "delivery.yaml"
WORKFLOWS = ".github/workflows"
WORKFLOW_SUFFIXES = (".yml", ".yaml")
LAB_OFF = "AGENTIHOOKS_LAB_OFF"
OUTPUT = "GITHUB_OUTPUT"
ALL_MUTANTS = "all"
LEFT = "left_to_gate_run"
PROG = "python -m scripts.ci_lab"
CLASSES = ("hotfix", "pull_request", "queue", "promotion", "backfill")
FRACTION = {"type": "number", "minimum": 0, "maximum": 1}
GATE_NAMES = {"type": "array", "items": {"type": "string", "minLength": 1}, "uniqueItems": True}
LAB_SCHEMA = {
    "type": "object",
    "required": ["authoritative", "mutation", "check_prefix"],
    "additionalProperties": False,
    "properties": {
        "authoritative": GATE_NAMES,
        "mutation": {
            "type": "object",
            "required": ["run_on", "mutants_per_changed_line", "arid"],
            "additionalProperties": False,
            "properties": {
                "run_on": {"enum": ["every_push", "ready"]},
                "mutants_per_changed_line": {"oneOf": [{"const": ALL_MUTANTS}, {"type": "integer", "minimum": 1}]},
                "arid": {"type": "array", "items": {"type": "string", "minLength": 1}},
            },
        },
        "check_prefix": {"type": "string", "minLength": 1},
        "gate_required": {"type": "boolean"},
        "whole_grade_required": {"type": "boolean"},
        LEFT: {"type": "object", "additionalProperties": {"type": "string", "pattern": r"\S"}},
        "retry": {
            "type": "object",
            "additionalProperties": False,
            "properties": {"lost": {"type": "integer", "minimum": 0}, "failed": {"type": "integer", "minimum": 0}},
        },
        "queue": {
            "type": "object",
            "additionalProperties": False,
            "properties": {"authoritative": GATE_NAMES, "full_suite_entries": {"type": "integer", "minimum": 1}},
        },
    },
}
DELIVERY_SCHEMA = {"type": "object", "required": ["lab"], "properties": {"lab": LAB_SCHEMA}}
RUNTIME_SCHEMA = {
    "type": "object",
    "required": ["classes", "backfill"],
    "additionalProperties": False,
    "properties": {
        "classes": {"type": "array", "items": {"enum": list(CLASSES)}, "minItems": 1, "uniqueItems": True},
        "backfill": {
            "type": "object",
            "required": ["auditShare", "moduleSweeps"],
            "additionalProperties": False,
            "properties": {"auditShare": FRACTION, "moduleSweeps": {"type": "boolean"}},
        },
    },
}


class DeliveryError(ValueError):
    """A delivery.yaml lab block or a runtime config that breaks its schema."""


def _validate(document: object, schema: Mapping[str, object], name: str) -> None:
    """Raise DeliveryError naming the failing path when the document breaks the schema."""
    try:
        jsonschema.validate(document, schema)
    except jsonschema.ValidationError as error:
        where = ".".join(str(part) for part in error.absolute_path)
        raise DeliveryError(f"{name} {where}: {error.message}") from error


def gates(root: Path) -> frozenset[str]:
    """Return the job ids of every workflow under the tree's workflow folder."""
    names: set[str] = set()
    for path in sorted((root / WORKFLOWS).iterdir()):
        if path.suffix in WORKFLOW_SUFFIXES:
            names.update(yaml.safe_load(path.read_text())["jobs"])
    return frozenset(names)


def lab(root: Path) -> Mapping[str, Any]:
    """Return the lab block of the tree's delivery.yaml, validated against the schema, the tree's own gates and the
    context names the lab supplies to the static gates of each listed job."""
    document = yaml.safe_load((root / DELIVERY).read_text())
    _validate(document, DELIVERY_SCHEMA, DELIVERY)
    block = document["lab"]
    known = gates(root)
    listed = {
        "lab.authoritative": block["authoritative"],
        "lab.queue.authoritative": block.get("queue", {}).get("authoritative", []),
    }
    for key, names in {**listed, f"lab.{LEFT}": block.get(LEFT, {})}.items():
        unknown = sorted(set(names) - known)
        if unknown:
            raise DeliveryError(f"{key} names unknown gates: {', '.join(unknown)}")
    refused = static_gates.ungradable(root, listed)
    if refused:
        raise DeliveryError(" ".join(refused))
    return block


def lab_block(document: str) -> Mapping[str, Any]:
    """Return the lab block of a delivery.yaml document, validated against its schema."""
    data = yaml.safe_load(document)
    jsonschema.validate(data, DELIVERY_SCHEMA)
    return data["lab"]


def authoritative_gates(block: Mapping[str, Any], tier: Priority) -> frozenset[str]:
    """Return the gates a delivery.yaml lab block lists as authoritative for a hotfix, pull request or merge group
    grade: lab.queue.authoritative for a merge group grade and lab.authoritative for the others."""
    if tier == Priority.QUEUE:
        queue: Mapping[str, Any] = block.get("queue", {})
        return frozenset(queue.get("authoritative", ()))
    return frozenset(block["authoritative"])


def posts_gate(git: Callable[..., str], head: str, graded: str) -> bool:
    """Return whether the lab posts `Gate — Required` on a promotion head: it carries the tree of the graded dev
    revision its branch names, and its own delivery.yaml sets lab.gate_required."""
    trees = set(git("rev-parse", f"{head}^{{tree}}", f"{graded}^{{tree}}").split())
    return len(trees) == 1 and bool(lab_block(git("show", f"{head}:{DELIVERY}")).get("gate_required"))


def needs_whole_grade(git: Callable[..., str], head: str) -> bool:
    """Return whether the head's own delivery.yaml makes the lab's whole grade of the promoted revision a need of the
    gate the lab posts for main."""
    return bool(lab_block(git("show", f"{head}:{DELIVERY}")).get("whole_grade_required"))


def left_to_gate_run(git: Callable[..., str], head: str) -> frozenset[str]:
    """Return the jobs the head's own delivery.yaml leaves to GitHub's whole gate run, each with its reason."""
    return frozenset(lab_block(git("show", f"{head}:{DELIVERY}")).get(LEFT, {}))


def _eligible(grader_root: Path, gates: Sequence[str]) -> tuple[str, ...]:
    policy = grader_root / static_exclusions.PATH
    excluded = static_exclusions.read(policy.read_text()) if policy.is_file() else {}
    return static_exclusions.authority(gates, excluded)


def authoritative(grader_root: Path) -> tuple[str, ...]:
    """Return the grader's configured lab gates without excluded calling jobs."""
    return _eligible(grader_root, lab(grader_root)["authoritative"])


def _switched(grader_root: Path, environ: Mapping[str, str], listed: Callable[[], Sequence[str]]) -> list[str]:
    """Return the listed gates the off switch leaves to the lab: every one while it is empty or false, and those it does
    not name while it is a comma separated list of jobs. Any other value, true or a list with a name no workflow job
    has, leaves none and reads no list, so a misspelled name never gives the lab a gate."""
    value = environ.get(LAB_OFF, "").strip()
    off = frozenset[str]() if value in ("", "false") else frozenset(name.strip() for name in value.split(","))
    if value == "true" or off - gates(grader_root):
        return []
    return [gate for gate in listed() if gate not in off]


def cutover(grader_root: Path, environ: Mapping[str, str]) -> list[str]:
    """Return the gates Actions skips: the authoritative gates the off switch leaves to the lab."""
    return _switched(grader_root, environ, lambda: authoritative(grader_root))


def queue_cutover(grader_root: Path, environ: Mapping[str, str]) -> list[str]:
    """Return the gates the lab is to grade on merge groups: lab.queue.authoritative of the grader copy, less those the
    off switch hands back."""

    def listed() -> tuple[str, ...]:
        """Return the merge group gates without excluded calling jobs."""
        return _eligible(grader_root, lab(grader_root).get("queue", {}).get("authoritative", []))

    return _switched(grader_root, environ, listed)


def runtime(document: Mapping[str, object]) -> Mapping[str, object]:
    """Validate the scheduler runtime config the chart mounts and return it."""
    _validate(document, RUNTIME_SCHEMA, "runtime")
    return document


def load_runtime(path: Path) -> Mapping[str, object]:
    """Read and validate the mounted scheduler runtime config file."""
    document = yaml.safe_load(path.read_text())
    if isinstance(document, dict):
        cast(dict[str, object], document).pop("budget", None)
    return runtime(cast(Mapping[str, object], document))


def main(argv: Sequence[str], environ: Mapping[str, str]) -> int:
    """Run cutover, which appends skip=<json> to GITHUB_OUTPUT, or runtime, which validates a runtime config file.

    Either exits 1 when its input is invalid.
    """
    parser = argparse.ArgumentParser(prog=PROG)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("cutover").add_argument("--grader-root", type=Path, required=True)
    commands.add_parser("runtime").add_argument("path", type=Path)
    arguments = parser.parse_args(argv)
    try:
        if arguments.command == "runtime":
            load_runtime(arguments.path)
            return 0
        skip = cutover(arguments.grader_root, environ)
    except DeliveryError as error:
        print(error, file=sys.stderr)
        return 1
    with Path(environ[OUTPUT]).open("a") as output:
        output.write(f"skip={json.dumps(skip)}\n")
    return 0
