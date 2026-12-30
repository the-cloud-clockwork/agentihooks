"""Live check that a publish the prepush check refuses names the failed gate with its finding, though a clean gate that
ran later wrote to the error stream."""

import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from scripts.feature_checks.prepush_docs_words import SETTINGS

FINDING = "probe.py: a finding"
CLEAN = "0 findings"
STEPS = [
    ("first gate", [sys.executable, "-c", f"raise SystemExit(print({FINDING!r}) or 1)"]),
    ("last gate", [sys.executable, "-c", f"import sys; print({CLEAN!r}, file=sys.stderr)"]),
]
LONG_STEPS = [
    ("long gate", [sys.executable, "-c", f"raise SystemExit(print({FINDING + '\n'!r} * 1000) or 1)"]),
    *STEPS,
]
CHECK = """
import sys
from pathlib import Path
from unittest.mock import patch
sys.path.insert(0, {code!r})
from scripts import ci_prepush
with patch.object(ci_prepush, "plan", return_value={steps!r}):
    sys.exit(ci_prepush.run(Path.cwd(), "HEAD"))
"""
NAMED = f" failed: first gate\nci_prepush: first gate\n{FINDING}"
LEFT_OUT = f"{FINDING}\n... 961 lines left out, shown by: "
NEXT_GATE = f"{FINDING}\nci_prepush: first gate\n{FINDING}"


def _refusal(steps: list[tuple[str, list[str]]]) -> str:
    """The words of a publish the prepush check refuses after these steps, or nothing when it passes."""
    from scripts.swarm import publish
    from scripts.swarm.store import SwarmError

    code = str(Path(publish.__file__).resolve().parents[2])
    with TemporaryDirectory() as folder:
        settings = [part for setting in SETTINGS for part in ("-c", setting)]
        for words in (["init", "-q"], ["commit", "-q", "--allow-empty", "-m", "probe"]):
            subprocess.run(["git", *settings, "-C", folder, *words], check=True, capture_output=True, timeout=30)
        try:
            publish.prepush([sys.executable, "-c", CHECK.format(code=code, steps=steps)], Path(folder))
        except SwarmError as refused:
            return str(refused)
    return ""


def named() -> bool:
    """Whether the refusal of a red prepush check holds the failed gate and its finding and nothing of the clean one."""
    return _refusal(STEPS).endswith(NAMED)


def cut() -> bool:
    """Whether the refusal counts the findings it leaves out of a long failed gate and still ends with the next one."""
    said = _refusal(LONG_STEPS)
    return LEFT_OUT in said and said.endswith(NEXT_GATE)
