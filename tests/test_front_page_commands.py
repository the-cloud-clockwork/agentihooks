"""The front page of the docs names only commands the command line has."""

import re
import shlex
import sys
from pathlib import Path
from typing import Any

import pytest

from scripts import install
from scripts.cli_parser import ArgumentParser

FRONT_PAGE = Path(__file__).resolve().parents[1] / "index.md"


class _Built(Exception):
    pass


def _parser(monkeypatch: pytest.MonkeyPatch) -> ArgumentParser:
    """The parser of the command line, taken before it reads a word, so no command runs."""
    built: list[ArgumentParser] = []

    def keep(self: ArgumentParser, *_args: Any, **_options: Any) -> None:
        built.append(self)
        raise _Built

    with monkeypatch.context() as patched:
        patched.setattr(ArgumentParser, "parse_args", keep)
        patched.setattr(sys, "argv", ["agentihooks"])
        with pytest.raises(_Built):
            install.main()
    return built[0]


def _commands() -> list[str]:
    """Each command of the shell examples, without the variables set before it."""
    blocks = re.findall(r"^```bash\n(.*?)^```", FRONT_PAGE.read_text(), re.DOTALL | re.MULTILINE)
    return re.findall(r"^(?:\w+=\S+ )*(agentihooks .*)$", "".join(blocks), re.MULTILINE)


@pytest.mark.feature("front-page-commands-exist")
def test_the_command_line_accepts_every_command_of_the_front_page(monkeypatch: pytest.MonkeyPatch) -> None:
    parser, commands, refused = _parser(monkeypatch), _commands(), []
    for command in commands:
        try:
            parser.parse_args(shlex.split(command, comments=True)[1:])
        except SystemExit:
            refused.append(command)
    assert "agentihooks init" in commands
    assert refused == []
