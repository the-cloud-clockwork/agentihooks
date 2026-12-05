"""A custom command or shell alias that replaces the harness binary for every launch of that harness."""

import os
from collections.abc import Mapping

ENV = {"claude": "AGENTIHOOKS_CUSTOM_LAUNCH_AGENT_COMMAND_CC", "codex": "AGENTIHOOKS_CUSTOM_LAUNCH_AGENT_COMMAND_CX"}


def command(harness: str, environ: Mapping[str, str]) -> str:
    name = ENV.get(harness)
    return environ.get(name, "").strip() if name else ""


def wrap(override: str, command: list[str], environ: Mapping[str, str]) -> list[str]:
    shell = environ.get("SHELL") or "/bin/bash"
    return [shell, "-lic", f'{override} "$@"', "agentihooks-custom", *command[1:]]


def applied(harness: str, argv: list[str], environ: Mapping[str, str]) -> list[str]:
    """``argv`` run through the harness's custom launch command when one is set, else ``argv`` unchanged."""
    override = command(harness, environ)
    return wrap(override, argv, environ) if override else argv


def execvpe(harness: str, argv: list[str], environ: Mapping[str, str]) -> None:
    """Replace this process with ``argv``, through the harness's custom launch command ahead of every route."""
    final = applied(harness, argv, environ)
    os.execvpe(final[0], final, environ)
