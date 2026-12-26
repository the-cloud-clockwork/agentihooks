import json
from pathlib import Path
from typing import Any

import pytest

from scripts import dep_manifest

pytestmark = pytest.mark.unit

COLLECTED = ["tests/test_a.py::one", "tests/test_a.py::two", "tests/test_b.py::one", "tests/test_b.py::new"]
DEV = {
    "run": "5",
    "commit": "c" * 40,
    "global": None,
    "invalidated": 2,
    "tests": ["tests/test_a.py::one", "tests/test_b.py::one"],
}


def _deselect(tmp_path: Path, plan: dict[str, Any]) -> dict[str, Any]:
    path = tmp_path / "plan.json"
    path.write_text(json.dumps(plan))
    (tmp_path / "collected.json").write_text(json.dumps(COLLECTED))
    out = tmp_path / "reused.json"
    args = ["deselect", "--plan", str(path), "--collected", str(tmp_path / "collected.json"), "--out", str(out)]
    assert dep_manifest.main(args) == 0
    return json.loads(out.read_text())


def test_a_single_dev_plan_keeps_its_earlier_output(tmp_path, capsys):
    assert _deselect(tmp_path, DEV) == dep_manifest.deselect(DEV["tests"], COLLECTED)
    assert capsys.readouterr().out == "Reusing 2 collected tests; 0 test files are not collected\n"


def test_the_plan_flag_is_required(tmp_path):
    with pytest.raises(SystemExit):
        dep_manifest.main(["deselect", "--collected", str(tmp_path / "c.json"), "--out", str(tmp_path / "o.json")])
