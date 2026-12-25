"""is_operator_prompt reads WAKE_TEXT and NUDGE from scripts.inbox.wake, never scripts.swarm.tick."""

import subprocess
import sys
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit
ROOT = Path(__file__).resolve().parents[2]


@pytest.mark.feature("prompt-hook-skips-tick-import")
def test_is_operator_prompt_does_not_load_scripts_swarm_tick():
    result = subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys\n"
            "from hooks.context.swarm_heartbeat import is_operator_prompt\n"
            "is_operator_prompt('hello there', 'demo')\n"
            "assert 'scripts.swarm.tick' not in sys.modules, sorted(m for m in sys.modules if 'tick' in m)\n",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0, result.stderr
