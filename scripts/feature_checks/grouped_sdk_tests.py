"""Live check that the installed rule names the test that loads the tool library outside its worker group beside a
marked one, and nobody once every such test is marked. The planner itself needs pytest, which an install lacks."""

from pathlib import Path
from tempfile import TemporaryDirectory

from scripts import collection_imports

MARK = f"@pytest.mark.{collection_imports.SDK_GROUP}\n"
HELPER = "import pytest\nfrom scripts.lazy import load\n\n\n@pytest.fixture\ndef loaded():\n    load()\n\n\n"
MARKED = f"{MARK}def test_marked(loaded):\n    pass\n\n\n"
BESIDE = "def test_beside(loaded):\n    pass\n"


def holds() -> bool:
    with TemporaryDirectory() as folder:
        root = Path(folder)
        (root / "scripts").mkdir()
        (root / "scripts/lazy.py").write_text("def load():\n    import mcp\n", encoding="utf-8")
        partly = collection_imports.ungrouped_sdk_tests(root, HELPER + MARKED + BESIDE)
        whole = collection_imports.ungrouped_sdk_tests(root, HELPER + MARKED + MARK + BESIDE)
    return partly == ["test_beside"] and not whole
