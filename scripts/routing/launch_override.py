"""A custom command or shell alias that replaces the harness binary for every launch of that harness."""

from collections.abc import Mapping

ENV = {"claude": "AGENTIHOOKS_CUSTOM_LAUNCH_AGENT_COMMAND_CC", "codex": "AGENTIHOOKS_CUSTOM_LAUNCH_AGENT_COMMAND_CX"}


def command(harness: str, environ: Mapping[str, str]) -> str:
    name = ENV.get(harness)
    return environ.get(name, "").strip() if name else ""


def wrap(override: str, command: list[str], environ: Mapping[str, str]) -> list[str]:
    shell = environ.get("SHELL") or "/bin/bash"
    return [shell, "-lic", f'{override} "$@"', "agentihooks-custom", *command[1:]]
