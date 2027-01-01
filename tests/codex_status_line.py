"""The status line the operator ordered on 1 January 2027, in the order the operator gave."""

import json
from pathlib import Path

import pytest

ORDERED = [
    "model-with-reasoning",
    "fast-mode",
    "current-dir",
    "used-tokens",
    "context-used",
    "five-hour-limit",
    "weekly-limit",
    "context-window-size",
    "permissions",
    "approval-mode",
    "thread-name",
]


def in_codex(monkeypatch: pytest.MonkeyPatch, home: Path) -> Path:
    """Stand in a Codex session of *home*, whose config holds the ordered list."""
    home.mkdir(exist_ok=True)
    monkeypatch.setenv("AGENTIHOOKS_TARGET", "codex")
    monkeypatch.setenv("CODEX_HOME", str(home))
    config = home / "config.toml"
    config.write_text(f"[tui]\nstatus_line = {json.dumps(ORDERED)}\n")
    return config
