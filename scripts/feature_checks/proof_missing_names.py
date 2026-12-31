"""Live check that a focused proof refuses a test its file does not define, asked of the installed code over a made up
test file, and that both proof actions ask it before any test starts."""

import io
import os
from contextlib import redirect_stdout
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

ASKED = "run: python -m scripts.ci_proof_names\n"
STARTS = {
    ".github/jobs/proofs/tests-plan/action.yml": "scripts.ci_proof_legs plan",
    ".github/jobs/proofs/focused-tests/action.yml": "- name: Fetch the history selected tests read",
}


def _asked(*tests: str) -> tuple[int, str]:
    from scripts import ci_proof_names

    said = io.StringIO()
    with patch.dict(os.environ, {"TEST_PATHS": " ".join(tests), "EXISTING_ONLY": ""}), redirect_stdout(said):
        return ci_proof_names.main(), said.getvalue()


def refused() -> bool:
    """Whether the missing test alone is named and refused, and each action asks before it goes on."""
    from scripts.feature_checks import shipped_file

    with TemporaryDirectory() as folder:
        file = Path(folder) / "test_probe.py"
        file.write_text("def test_here():\n    pass\n")
        here, gone = f"{file}::test_here", f"{file}::test_gone"
        code, said = _asked(here, gone)
        if (code, _asked(here)) != (1, (0, "")) or gone not in said or here in said:
            return False
    actions = [shipped_file.text(path).partition(start) for path, start in STARTS.items()]
    return all(start and ASKED in before for before, start, _ in actions)
