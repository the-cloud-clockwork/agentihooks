"""Live check that the size limits scan starts four processes at most, asked of the installed scan."""

from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import MagicMock, patch


def held() -> bool:
    """Whether the scan measures a file with one long function through a single pool that it holds to four processes."""
    from scripts import size_limits

    pool = MagicMock()
    pool.return_value.__enter__.return_value.map = map
    with (
        TemporaryDirectory() as folder,
        patch.object(size_limits, "files", return_value=[source := Path(folder).resolve() / "long.py"]),
        patch.object(size_limits, "_ruff", return_value=[]),
        patch.object(size_limits, "ProcessPoolExecutor", pool),
    ):
        source.write_text("def long():\n" + "    pass\n" * size_limits.FUNCTION_LINES)
        measured = size_limits.measure(source.parent)
    asked = [call.kwargs.get("max_workers") for call in pool.call_args_list]
    return asked == [4] and list(measured) == ["long.py::long"]
