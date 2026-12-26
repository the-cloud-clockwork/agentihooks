"""A test that looked for a missing document runs again once that document is there."""

import json
from pathlib import Path

import pytest

from scripts import dep_manifest
from tests.ci.test_dep_children import recorded

SCRIPT = (
    "from pathlib import Path\n"
    "def test_looks():\n    assert not Path('notes/guide.json').exists()\n"
    "def test_opens():\n    with pytest.raises(FileNotFoundError):\n        open('notes/guide.json')\n"
    "def test_looks_for_the_folder():\n    assert not Path('notes').is_dir()\n"
    "def test_child():\n    start(sys.executable, '-c', \"import os; os.path.exists('notes/guide.json')\")\n"
    "def test_other():\n    assert not Path('notes/other.json').exists()\n"
    "def test_none():\n    pass\n"
)
ASKERS = {"test_looks", "test_opens", "test_looks_for_the_folder", "test_child"}


@pytest.mark.feature("missing-document-reruns-its-askers")
def test_a_planted_document_reruns_the_recorded_tests_that_looked_for_it_alone(tmp_path: Path) -> None:
    root = tmp_path / "repository"
    rows = recorded(root, SCRIPT)
    report = tmp_path / "part.jsonl"
    report.write_text("".join(json.dumps(row) + "\n" for row in rows.values()))
    part = dep_manifest.build(tmp_path / ".coverage", [report], root, "c", "e")
    packed = json.dumps(dep_manifest.pack(dep_manifest.merge([part], "c", "e")))
    planned = dep_manifest.plan(dep_manifest.unpack(json.loads(packed)), [("notes/guide.json", None, None)], "41")
    assert set(planned["tests"]) == {f"test_sample.py::{name}" for name in rows.keys() - ASKERS}
