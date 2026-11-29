from typing import Any

import pytest

from scripts.swarm.cli_parser import build_parser

pytestmark = pytest.mark.feature("swarm-instruction-register-stores")


def test_culture_add_accepts_one_instruction_line() -> None:
    args = build_parser().parse_args(["probe", "culture", "add", "use current guidance"])
    assert (args.command, args.action, args.text) == ("culture", "add", "use current guidance")


def test_swarm_reindex_has_an_explicit_handler() -> None:
    args: Any = build_parser().parse_args(["probe", "reindex"])
    assert args.command == "reindex"
    assert callable(args.handler)
