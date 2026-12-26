"""Live check that a kept mutation result outlives a moved blank line, a comment and a reordered import, and not an
added import or a changed line."""

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from scripts.ci_mutation import kept

SOURCE = "import os\nimport re\n\n\ndef f(value):\n    return value + 1\n"
LAYOUT = "import re\n\nimport os\n\n# moved\ndef f(value):\n\n    return value + 1\n"
CODE = (SOURCE.replace("import re\n", "import re\nimport sys\n"), SOURCE.replace("value + 1", "value + 2"))


def _key(text: str) -> str:
    """Return the key of a file that holds the text and whose last line changed."""
    with TemporaryDirectory() as folder, patch.object(kept, "version", str):
        root = Path(folder)
        (root / "probe.py").write_text(text)
        return kept.keys(root, {"probe.py": {len(text.splitlines())}}, {"probe.py": []})["probe.py"]


def outlives() -> bool:
    key = _key(SOURCE)
    return _key(LAYOUT) == key and all(_key(text) != key for text in CODE)
