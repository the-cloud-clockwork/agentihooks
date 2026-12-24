"""Canonical digests and the per kind unit keys of the CI lab.

A key names every input that can change a verdict and starts with its kind and schema version,
so a schema bump is a cold cache. The day, the run id, the branch and the author never enter a key.
docs/reference/ci-lab.md holds the digest specification.
"""

import hashlib
import json
from collections.abc import Mapping
from dataclasses import dataclass, field

from scripts.ci_mutation import stats_cache
from scripts.profiles.sources import blob as blob_id

__all__ = [
    "LOCKFILE",
    "SCHEMAS",
    "GradeInputs",
    "MutantInputs",
    "StaticInputs",
    "StatsInputs",
    "TestInputs",
    "Toolchain",
    "blob_id",
    "digest",
    "grade_key",
    "mutant_key",
    "static_key",
    "stats_key",
    "test_key",
]

LOCKFILE = stats_cache.LOCKFILE
SCHEMAS: dict[str, int] = {"static": 1, "test": 1, "stats": stats_cache.SCHEMA, "mutant": 2, "grade": 1}


@dataclass(frozen=True)
class Toolchain:
    """What a unit runs on: interpreter, tool versions, lockfile, pyproject, worker image, environment key, and the
    test excludes and constraints, each left out of the record when the head has none."""

    interpreter: str
    tools: Mapping[str, str]
    lockfile: str
    pyproject: str
    image: str
    environment: Mapping[str, str]
    excludes: str = ""
    constraints: str = ""


@dataclass(frozen=True)
class StaticInputs:
    """The inputs of one static gate: the files it grades at head and base, the grader tree, and the commit id
    context values it reads, empty for a gate that reads none."""

    gate: str
    head: Mapping[str, str]
    base: Mapping[str, str]
    grader: str
    toolchain: Toolchain
    commit_ids: Mapping[str, str] = field(default_factory=dict[str, str])


@dataclass(frozen=True)
class TestInputs:
    """The inputs of one test batch: per test fingerprints, files opened outside the manifest, the invocation."""

    tests: Mapping[str, str]
    opened: Mapping[str, str]
    invocation: tuple[str, ...]
    toolchain: Toolchain


@dataclass(frozen=True)
class StatsInputs:
    """The inputs of one test file's mutation stats, field for field the stats cache identity."""

    path: str
    inputs: Mapping[str, str]
    scope: Mapping[str, tuple[int, ...]]
    measured: bool
    discovery: str
    sources: Mapping[str, str]
    options: tuple[str, ...]
    lockfile: str | None
    reads: tuple[str, ...] | None = None


@dataclass(frozen=True)
class MutantInputs:
    """The inputs of the mutants of one changed function."""

    module: str
    function: str
    definition: str
    module_code: str
    names: frozenset[str]
    mutmut: str
    runner: str
    covering: Mapping[str, str]
    toolchain: Toolchain


@dataclass(frozen=True)
class GradeInputs:
    """The identity of one grade, keyed on the test merge GitHub built for a pull request once one is resolved."""

    repository: str
    head: str
    base: str
    tier: str
    grader: str
    graded_commit: str = ""


def digest(record: dict[str, object]) -> str:
    """Return the sha256 hex digest of a record's canonical JSON: sorted keys, compact separators."""
    return hashlib.sha256(json.dumps(record, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _key(kind: str, inputs: dict[str, object]) -> str:
    schema = SCHEMAS[kind]
    return f"{kind}-v{schema}-{digest({'schema': schema, 'kind': kind, 'inputs': inputs})}"


def _toolchain(toolchain: Toolchain) -> dict[str, object]:
    record: dict[str, object] = {
        "interpreter": toolchain.interpreter,
        "tools": dict(toolchain.tools),
        "lockfile": toolchain.lockfile,
        "pyproject": toolchain.pyproject,
        "image": toolchain.image,
        "environment": dict(toolchain.environment),
    }
    present = {"excludes": toolchain.excludes, "constraints": toolchain.constraints}
    return record | {name: blob for name, blob in present.items() if blob}


def static_key(inputs: StaticInputs) -> str:
    """Return the key of one static gate's verdict; a gate that reads no commit id hashes exactly as one with no
    commit_ids field would, since an empty mapping is left out of the record."""
    record: dict[str, object] = {
        "gate": inputs.gate,
        "head": dict(inputs.head),
        "base": dict(inputs.base),
        "grader": inputs.grader,
        "toolchain": _toolchain(inputs.toolchain),
    }
    if inputs.commit_ids:
        record["commit_ids"] = dict(inputs.commit_ids)
    return _key("static", record)


def test_key(inputs: TestInputs) -> str:
    """Return the key of one test batch's verdict."""
    return _key(
        "test",
        {
            "tests": dict(inputs.tests),
            "opened": dict(inputs.opened),
            "invocation": list(inputs.invocation),
            "toolchain": _toolchain(inputs.toolchain),
        },
    )


def stats_key(inputs: StatsInputs) -> str:
    """Return the key of one test file's mutation stats.

    The record is hashed in the stats cache's own JSON form, default separators, so the digest
    equals the stats cache identity and the lab reuses the stats the cache already holds.
    """
    schema = SCHEMAS["stats"]
    context = {
        "schema": schema,
        "sources": dict(inputs.sources),
        "options": list(inputs.options),
        "runtime": inputs.lockfile,
    }
    identity = {
        "context": context,
        "path": inputs.path,
        "inputs": dict(inputs.inputs),
        "scope": {source: list(lines) for source, lines in inputs.scope.items()},
        "measured": inputs.measured,
        "discovery": inputs.discovery,
        "reads": list(inputs.reads) if inputs.reads is not None else None,
    }
    return f"stats-v{schema}-{hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()}"


def mutant_key(inputs: MutantInputs) -> str:
    """Return the key of the verdicts of one changed function's mutants."""
    return _key(
        "mutant",
        {
            "module": inputs.module,
            "function": inputs.function,
            "definition": inputs.definition,
            "module_code": inputs.module_code,
            "names": sorted(inputs.names),
            "mutmut": inputs.mutmut,
            "runner": inputs.runner,
            "covering": dict(inputs.covering),
            "toolchain": _toolchain(inputs.toolchain),
        },
    )


def grade_key(inputs: GradeInputs) -> str:
    """Return the key of one grade, the test merge GitHub built for a pull request included once resolved, so a
    rerequest after dev moved and a newer merge resolved grades under a new key."""
    data: dict[str, object] = {
        "repository": inputs.repository,
        "head": inputs.head,
        "base": inputs.base,
        "tier": inputs.tier,
        "grader": inputs.grader,
    }
    if inputs.graded_commit:
        data["graded_commit"] = inputs.graded_commit
    return _key("grade", data)
