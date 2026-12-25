"""Live check that a Codex install and its removal keep a start file limit the operator set and handle only their own,
played by the installed adapter in temporary homes."""

from collections.abc import Callable
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from unittest.mock import patch

LIMIT = "project_doc_max_bytes"
LEAST, HIS = 65_536, 20_000
Step = Callable[[Path], None]


def _install(home: Path) -> None:
    adapter = _adapter(home)
    adapter.write_instructions("\n".join(adapter.markers), [])


def _remove(home: Path) -> None:
    _adapter(home).teardown()


def _forget(home: Path) -> None:
    """Leave the home of an install that kept no record of the limit."""
    adapter = _adapter(home)
    adapter._managed_sidecar(home).unlink(missing_ok=True)


def _set(value: int) -> Step:
    def by_hand(home: Path) -> None:
        (home / "config.toml").write_text(f"{LIMIT} = {value}\n")

    return by_hand


def _adapter(home: Path) -> Any:
    from scripts.targets.codex_target import CodexAdapter

    class Probe(CodexAdapter):
        def home(self) -> Path:
            return home

    return Probe()


def _left(*steps: Step) -> int | None:
    """The limit a new home holds after these steps."""
    with TemporaryDirectory() as folder:
        home = Path(folder)
        for step in steps:
            step(home)
        return _adapter(home)._load_toml(home / "config.toml").get(LIMIT)


def kept() -> bool:
    """Whether his limit stays through installs and a removal, and an install sets and removes its own."""
    with (
        patch("scripts.targets.codex_target.clear_managed_mcp"),
        patch("scripts.targets._common.managed_mcp_names", return_value=[]),
        redirect_stdout(StringIO()),
    ):
        return (
            _left(_install) == LEAST
            and _left(_install, _install, _remove) is None
            and _left(_install, _forget, _install, _remove) is None
            and _left(_install, _set(HIS), _install, _remove) == HIS
            and all(
                _left(_set(value), _install, _install) == value == _left(_set(value), _install, _install, _remove)
                for value in (HIS, LEAST)
            )
        )
