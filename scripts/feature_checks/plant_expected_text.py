"""Live check that a planted fault may only expect a text its check prints, played on a stand in check, since a session's
machine holds no plant catalog."""

import importlib
from pathlib import Path
from tempfile import TemporaryDirectory

CHECK = 'def test_no_surge() -> None:\n    raise AssertionError(f"the rollout asks for {1} spare pods")\n'
PLANTED = "maxSurge: 1\n"
EXPECTED = {
    "test_no_surge": True,
    "the rollout asks for": True,
    "asks for 1 spare pods": True,
    "asks for 2 spare pods": False,
    "The rollout requests surge capacity": False,
}


def told_apart() -> bool:
    """Whether a text the check prints is accepted and a sentence it never prints is refused."""
    plant_texts = importlib.import_module("scripts.ci_lab.plant_texts")
    static_gate = importlib.import_module("scripts.ci_lab.static_gates").StaticGate
    with TemporaryDirectory() as folder:
        root = Path(folder)
        (root / "rollout.py").write_text(CHECK)
        run = "python -m pytest -q rollout.py"
        gate = static_gate("semgrep/charts/rollout", "semgrep/charts", "Rollout", ("python",), (), run, (".",), (".",))
        found = plant_texts.messages(root, gate)
        return {text: plant_texts.printed(text, found, PLANTED) for text in EXPECTED} == EXPECTED
