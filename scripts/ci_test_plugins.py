from __future__ import annotations

import argparse
import re
from pathlib import Path

import yaml


def plugin_args(workflow: Path) -> list[str]:
    document = yaml.safe_load(workflow.read_text())
    commands = [step["run"] for step in document["jobs"]["unit"]["steps"] if step.get("id") == "tests"]
    if len(commands) != 1:
        raise ValueError("expected one unit test step for plugin exclusions")
    lines = [line for line in commands[0].splitlines() if "pytest.main(" in line or "-m pytest " in line]
    if len(lines) != 1:
        raise ValueError("expected one pytest command for plugin exclusions")
    plugins = re.findall(r"(?:^|\s)-p\s+(no:[\w.-]+)(?=\s|$)", lines[0])
    if not plugins:
        raise ValueError("the full pytest command has no plugin exclusions")
    options = [token for plugin in plugins for token in ("-p", plugin)]
    for name in ("timeout", "timeout-method"):
        values = re.findall(rf"(?:^|\s)(--{name}=\S+)(?=\s|$)", lines[0])
        if len(values) != 1:
            raise ValueError(f"expected one --{name} option in the full pytest command")
        options.extend(values)
    evidence = re.findall(r"(?:^|\s)-p\s+(tests\.ci_leg_evidence)(?=\s|$)", lines[0])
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
    args = parser.parse_args()
    try:
        plugins = plugin_args(args.workflow)
    except (OSError, ValueError, KeyError, TypeError, yaml.YAMLError) as exc:
        parser.error(f"Cannot read pytest plugin exclusions: {exc}")
    print(" ".join(plugins))


if __name__ == "__main__":
    main()
