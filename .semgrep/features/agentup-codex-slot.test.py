import json
from pathlib import Path

from scripts import aicode_tokens


def forget(path: Path, names: list[str], gone: str) -> None:
    # ruleid: feature-agentup-codex-slot
    path.write_text(json.dumps([name for name in names if name != gone]))


def renumber(path: Path, names: list[str]) -> None:
    # ruleid: feature-agentup-codex-slot
    aicode_tokens.atomic_write(path, json.dumps(sorted(names)).encode(), 0o600)


def number(path: Path, names: list[str], fresh: list[str]) -> None:
    # ok: feature-agentup-codex-slot
    aicode_tokens.atomic_write(path, json.dumps([*names, *fresh]).encode(), 0o600)
