import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit


@pytest.mark.feature("broadcast-delivery-file-keeps-session-registry")
def test_a_session_can_register_and_prompt_without_the_delivery_file(tmp_path: Path) -> None:
    script = """
import importlib.util
import os
import sys
from pathlib import Path

original = importlib.util.find_spec

def without_delivery(name, package=None):
    return None if name == "hooks.context.broadcast_text" else original(name, package)

importlib.util.find_spec = without_delivery
from hooks.context import broadcast

assert not broadcast.HAS_TEXT
assert not hasattr(broadcast, "check_and_inject_broadcasts")
broadcast._sessions_path = lambda: Path(sys.argv[1]) / "sessions.json"
broadcast.register_session("without-text", os.getpid(), sys.argv[1], "canary", name="without-text-canary")
from hooks import hook_manager

hook_manager._prompt_broadcasts("without-text")
assert broadcast.get_active_sessions()["without-text"]["name"] == "without-text-canary"
print("registered without broadcast delivery")
"""
    result = subprocess.run(
        [sys.executable, "-c", script, str(tmp_path)],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert result.returncode == 0, result.stderr
    assert "registered without broadcast delivery" in result.stdout
