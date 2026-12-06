"""Deliver the operator's gws sign in from OpenBao into the gws config folder and check that gws reads it as signed in."""

from collections.abc import Callable, Mapping
from pathlib import Path


def install(environ: Mapping[str, str], home: Path) -> str:
    """Write the gws files from the OpenBao record gws; empty when delivered, otherwise why not."""
    return "gws: install is not built"


def status(argv: list[str]) -> str:
    """The standard output of one gws command."""
    return ""


def check(run: Callable[[list[str]], str] = status) -> str:
    """Empty when gws auth status reads token_valid true, otherwise why not."""
    return "gws: check is not built"


def main(argv: list[str] | None = None) -> int:
    return 2
