"""Live check that the installed checker of the locked tests takes a replaced assertion only with its written entry,
asked over made up trees."""

import json
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory

REASON = "The planted value changed."


def _tree(root: Path, value: int) -> Path:
    from scripts import locked_tests

    module = root / locked_tests.LOCKED[0]
    module.parent.mkdir(parents=True)
    module.write_text(f"def test_planted():\n    assert {value}\n")
    locked_tests.main(["--write", "--head", str(root)])
    return root


def _passes(base: Path, head: Path, reason: str | None = None) -> bool:
    from scripts import locked_tests

    if reason is not None:
        key = f"{locked_tests.LOCKED[0]}::test_planted"
        old, new = (json.loads((root / locked_tests.MANIFEST).read_text())[key] for root in (base, head))
        named = {"test": key, "text": old["texts"][0], "successor": new["texts"][0]}
        new["retired"] = [{**named, "reason": reason, "task": "t-planted"}]
        (head / locked_tests.MANIFEST).write_text(json.dumps({key: new}))
    return locked_tests.main(["--base", str(base), "--head", str(head)]) == 0


def retired() -> bool:
    with TemporaryDirectory() as name, redirect_stdout(StringIO()):
        base, head = _tree(Path(name) / "base", 1), _tree(Path(name) / "head", 2)
        silent = _passes(base, head)
        written = _passes(base, head, REASON)
        unreasoned = _passes(base, head, "")
    return written and not silent and not unreasoned
