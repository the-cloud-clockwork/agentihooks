from __future__ import annotations

import argparse
import os
import re
import shlex
from pathlib import Path
from typing import Any

import yaml

PROOF_OPTIONS = (
    ["-v"],
    ["-n", "$workers"],
    ["--dist", "loadgroup"],
    ["-p", "tests.flake_ledger"],
    ["--tb=short"],
)
# GitHub refuses NODE_OPTIONS in the environment file, so the proof's test step exports it under its own name.
GATE_ENV = {
    "PYTEST_ADDOPTS": "PYTEST_ADDOPTS",
    "DEP_INPUTS_DIR": "DEP_INPUTS_DIR",
    "JS_COVERAGE_DIR": "JS_COVERAGE_DIR",
    "NODE_OPTIONS": "COVERAGE_NODE_OPTIONS",
}


def unit_step(workflow: Path) -> tuple[dict[str, Any], str]:
    document = yaml.safe_load(workflow.read_text())
    steps = [step for step in document["jobs"]["unit"]["steps"] if step.get("id") == "tests"]
    if len(steps) != 1:
        raise ValueError("expected one unit test step for plugin exclusions")
    lines = [line for line in steps[0]["run"].splitlines() if "pytest.main(" in line or "-m pytest " in line]
    if len(lines) != 1:
        raise ValueError("expected one pytest command for plugin exclusions")
    return steps[0], lines[0]


def gate_args(workflow: Path) -> list[str]:
    """Every option of a unit part that neither selects its tests nor stands in the proof's own command."""
    found = re.search(r"pytest\.main\(.*?'\s+tests/\s+(.*?)\s+\|\|", unit_step(workflow)[1])
    if not found:
        raise ValueError("the full pytest command names no options after tests/")
    options = shlex.split(found[1])
    for shared in (["--shard", "$SHARD"], *PROOF_OPTIONS):
        at = [n for n in range(len(options)) if options[n : n + len(shared)] == shared]
        if len(at) != 1:
            raise ValueError(f"expected one {' '.join(shared)} in the full pytest command")
        del options[at[0] : at[0] + len(shared)]
    if any(re.search(r"[\s$`]", option) for option in options):
        raise ValueError("the full pytest command has an option only its own job can fill in")
    return options


def gate_env(workflow: Path, workspace: str) -> dict[str, str]:
    given = unit_step(workflow)[0]["env"]
    env = {}
    for name, target in GATE_ENV.items():
        found = re.search(r"&& format\('([^']*)', github\.workspace\) \|\|", given[name])
        if not found:
            raise ValueError(f"the full pytest command sets {name} in a form this reader does not know")
        env[target] = found[1].replace("{0}", workspace)
    return env


def plugin_args(workflow: Path) -> list[str]:
    line = unit_step(workflow)[1]
    plugins = re.findall(r"(?:^|\s)-p\s+(no:[\w.-]+)(?=\s|$)", line)
    if not plugins:
        raise ValueError("the full pytest command has no plugin exclusions")
    options = [token for plugin in plugins for token in ("-p", plugin)]
    for name in ("timeout", "timeout-method"):
        values = re.findall(rf"(?:^|\s)(--{name}=\S+)(?=\s|$)", line)
        if len(values) != 1:
            raise ValueError(f"expected one --{name} option in the full pytest command")
        options.extend(values)
    evidence = re.findall(r"(?:^|\s)-p\s+(tests\.ci_leg_evidence)(?=\s|$)", line)
    if len(evidence) != 1:
        raise ValueError("expected one timeout diagnostic plugin in the full pytest command")
    return [*options, "-p", evidence[0]]


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Read plugin exclusions and timeout policy from the full Tests command."
    )
    parser.add_argument(
        "workflow", nargs="?", type=Path, default=Path(__file__).resolve().parents[1] / ".github/workflows/test.yml"
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--gate", action="store_true", help="read every option of a unit part except its selection")
    mode.add_argument("--gate-env", action="store_true", help="read the coverage environment of a unit part")
    args = parser.parse_args()
    try:
        if args.gate_env:
            env = gate_env(args.workflow, os.environ.get("GITHUB_WORKSPACE", str(Path.cwd())))
            print("\n".join(f"{name}={value}" for name, value in env.items()))
            return
        options = gate_args(args.workflow) if args.gate else plugin_args(args.workflow)
    except (OSError, ValueError, KeyError, TypeError, yaml.YAMLError) as exc:
        parser.error(f"Cannot read pytest plugin exclusions: {exc}")
    print(" ".join(options))


if __name__ == "__main__":
    main()
