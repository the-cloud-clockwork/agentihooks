"""Live check that the plan of the planted fault proof refuses an unknown name, played on a stand in catalog, since a
session's machine holds none."""

import json
from contextlib import redirect_stderr
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from scripts.ci_lab import plant_names, plant_proofs

UNKNOWN = "no-such-plant"
PLANNED = {"lint.lint-check": ["lint.lint-check"], "": ["lint", "gate-script"]}


def refused_by_name() -> bool:
    """Whether a known name and an empty input give their run list and an unknown name is told and plans nothing."""
    with TemporaryDirectory() as folder:
        root = Path(folder)
        for name in ("lint", "gate-script", "lint.lint-check"):
            (root / f"{name}.json").touch()
        output = root / "output"
        said = StringIO()
        with patch.object(plant_proofs, "CATALOG", root), redirect_stderr(said):
            refused = plant_names.main({"PLANTS": f"lint {UNKNOWN}", "GITHUB_OUTPUT": str(output)}) != 0
            if not refused or UNKNOWN not in said.getvalue() or output.exists():
                return False
            for asked, planned in PLANNED.items():
                output.write_text("")
                accepted = plant_names.main({"PLANTS": asked, "GITHUB_OUTPUT": str(output)}) == 0
                if not accepted or output.read_text() != f"matrix={json.dumps({'plant': planned})}\n":
                    return False
    return True
