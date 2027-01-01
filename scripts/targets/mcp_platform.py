import re
import sys
from typing import Any

from profiles.environment import windows_drive


def windows_program(command: str) -> bool:
    value = command.strip().strip("\"'")
    return bool(
        windows_drive(value)
        or re.match(r"^[A-Za-z]:[\\/]", value)
        or value.startswith("\\\\")
        or value.lower().endswith((".exe", ".cmd", ".bat", ".com"))
    )


def declaration(spec: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in spec.items() if key != "platform_overrides"}


def for_host(spec: dict[str, Any]) -> dict[str, Any] | None:
    entry = declaration(spec)
    overrides: dict[str, dict[str, Any]] = spec.get("platform_overrides") or {}
    entry.update(overrides.get(sys.platform) or {})
    if sys.platform != "linux" or not entry.get("command"):
        return entry
    if windows_program(str(entry["command"])):
        return None
    args: list[str] = entry.get("args") or []
    for index, arg in enumerate(args):
        value = str(arg)
        if value == "--executable-path" and index + 1 < len(args) and windows_program(str(args[index + 1])):
            return None
        if value.startswith("--executable-path=") and windows_program(value.split("=", 1)[1]):
            return None
    return entry


def servers_for_host(servers: dict[str, Any]) -> dict[str, Any]:
    return {name: entry for name, spec in servers.items() if (entry := for_host(spec)) is not None}
