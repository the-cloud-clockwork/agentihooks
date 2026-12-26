"""Live check that a kept mutation result outlives a moved blank line, a comment and a reordered import, and not an
added import or a changed line."""

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from scripts.ci_mutation import kept

SOURCE = "import os\nimport re\n\n\ndef f(value):\n    return value + 1\n"
LAYOUT = "import re\n\nimport os\n\n# moved\ndef f(value):\n\n    return value + 1\n"
CODE = ((SOURCE.replace("import re\n", "import re\nimport sys\n"), 7), (SOURCE.replace("value + 1", "value + 2"), 6))


def _key(text: str, changed: int) -> str:
    with TemporaryDirectory() as folder, patch.object(kept, "version", str):
        root = Path(folder)
        (root / "probe.py").write_text(text)
        return kept.keys(root, {"probe.py": {changed}}, {"probe.py": []})["probe.py"]


def outlives() -> bool:
    key = _key(SOURCE, 6)
    return _key(LAYOUT, 8) == key and all(_key(text, changed) != key for text, changed in CODE)
