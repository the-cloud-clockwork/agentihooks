"""The fresh session check that the bundle's Google client secret dependency skips where no shared sign in file is."""

import json
from pathlib import Path
from typing import Any

import pytest

from hooks.context import profile_chain
from scripts.feature_checks import google_secret_skipped
from scripts.swarm import fresh_proof

pytestmark = pytest.mark.unit

CHECK = "google-secret-skipped"
ENTRY = "google-mcp-client-secret"
SCRIPT = "skills/reauth-google/scripts/mcp_client_secret.py"
SKIPS = """
import json, os, pathlib, sys
home = pathlib.Path.home()
servers = json.loads((home / ".claude.json").read_text())["mcpServers"]
assert any(".googleapis.com/" in row["url"] and row["oauth"]["clientId"] for row in servers.values())
assert not (home / ".claude" / ".credentials.json").exists()
assert not (home / ".config" / "gws" / "client_secret.json").exists()
assert "SESSION_ONLY" not in os.environ
print("skipped: this machine has no shared file")
"""
SILENT = SKIPS.replace("print(", "str(")


def fails_on(action: str) -> str:
    return f"{SKIPS}\nsys.exit(sys.argv[1] == {action!r})\n"


def bundle(root: Path, script: str, entry: str = ENTRY) -> dict[str, Any]:
    file = root / ".claude" / SCRIPT
    file.parent.mkdir(parents=True)
    file.write_text(script)
    command = f'python3 "${{CLAUDE_CONFIG_DIR:-$HOME/.claude}}/{SCRIPT}"'
    row = {
        "id": entry,
        "kind": "pip",
        "check": ["sh", "-c", f"{command} check"],
        "install": ["sh", "-c", f"{command} install"],
    }
    (root / "deps.json").write_text(json.dumps({"deps": [row]}))
    return {"bundle": {"path": str(root)}}


@pytest.mark.feature("google-secret-skipped-check")
@pytest.mark.parametrize(
    ("script", "expected"),
    [(SKIPS, True), (fails_on("check"), False), (fails_on("install"), False), (SILENT, False)],
    ids=["skips", "check fails", "install fails", "says nothing"],
)
def test_the_check_passes_only_when_check_and_install_skip_and_say_so(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, script: str, expected: bool
) -> None:
    assert fresh_proof.CHECKS[CHECK] is google_secret_skipped.skipped
    state = bundle(tmp_path, script)
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(tmp_path / "login"))
    monkeypatch.setenv("SESSION_ONLY", "1")
    monkeypatch.setattr(profile_chain, "read_state", lambda: state)
    assert fresh_proof.CHECKS[CHECK]() is expected


@pytest.mark.feature("google-secret-skipped-check")
def test_the_check_fails_without_a_bundle_its_list_or_its_entry(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    state: dict[str, Any] = {}
    monkeypatch.delenv("AGENTIHOOKS_BUNDLE_PATH", raising=False)
    monkeypatch.setattr(profile_chain, "read_state", lambda: state)
    assert fresh_proof.CHECKS[CHECK]() is False
    state.update(bundle(tmp_path, SKIPS, entry="another-dependency"))
    assert fresh_proof.CHECKS[CHECK]() is False
    (tmp_path / "deps.json").unlink()
    assert fresh_proof.CHECKS[CHECK]() is False
